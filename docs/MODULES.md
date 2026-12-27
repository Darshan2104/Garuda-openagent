---
search:
  boost: 0.1
---

# Garuda — Module Map

What each package owns and the file to open first. Read
[ARCHITECTURE.md](ARCHITECTURE.md) for how these fit together at run time.

The historical build-order plan (39 modules across 8 phases, all complete) is in
[archive/2026-07-17-MODULES-build-phases.md](archive/2026-07-17-MODULES-build-phases.md).
It is provenance, not a map.

## `garuda/types.py`

The shared vocabulary: `Message`, `ToolCall`, `ToolResult`, `ExecResult`,
`AgentConfig`, `AgentResult`, and the default system prompt. Everything imports
from here; it imports from nothing in the package. Keep it dependency-free — a
module-level import in `types.py` becomes a cycle everywhere.

## `core/` — the loop and its gates

`DefaultAgent` used to be one ~500-line `run()` doing setup, turns, and completion.
It is now four collaborators; read `loop.py` for control flow, the others to change
a behaviour.

| File | Owns |
|---|---|
| `loop.py` | `DefaultAgent`: the turn loop, and nothing else. Model call → tool step → repeat. Re-exports the constants callers import from here. |
| `run_state.py` | `prepare_run` (assembly: tool filtering, buffer, context bootstrap, subagent/collection wiring, deadline) and `RunState` (what the loop reads and writes, plus result building). |
| `acceptance.py` | C.5 attributed verification: runs `user-config`, `trusted-project` and `user-request` checks after a session, writes a receipt each (authority, command, code fingerprint, exit code, bounded redacted output), runs a `mode: docker` check in the C.8a read-only container (refused with a typed code when Docker or its image is missing; `docker_checks_refusal` is the same question asked when a run or flow starts), labels that container with its session and launching process so `remove_orphaned_check_containers` (called by `garuda runtime recover`) can remove one a killed Garuda left, voids a check that changes the tree, withholds a pass when the session changed that check's own test infrastructure, and derives verification; agent-suggested checks only ever set the self-check. |
| `acceptance_runner.py`, `acceptance_request.py` | Internal asynchronous acceptance boundary for frozen authorized checks and a parent-owned candidate/evidence context. Checks retain the caller's lease, apply effective permission ceilings, use the shared receipt policy, and quarantine the owner on execution/publication uncertainty. No CLI or flow activation is added here. |
| `acceptance_records.py` | Private, phase-scoped intent, launch authorization and immutable receipt records. Duplicate attempts reconcile without replay; lost authorization or receipt publication remains uncertain. |
| `acceptance_work.py`, `acceptance_worker.py` | Fixed supervised helpers for source/lease/candidate validation and durable publication, keeping filesystem locks, Git and writers off the event loop. |
| `steering.py` | Every message the harness injects between turns: budget notices, the budget-review and final-turn nudges, repetition and failure-streak detection, and the no-tool-response counter. Repetition and failure-streak counters keep running after a nudge, so an ignored nudge escalates (the failure-streak escalation lists the recent failing calls) instead of repeating word for word. A wind-down requested mid-turn (`pending_stop`: repeated blocked failures or `no_tool_stop_after` tool-free responses) becomes the reserved final turn with a `stop_reason`, which `loop.py::_exhausted` reports. Notes are *queued*, never appended mid-turn — see its docstring for why. |
| `repeat_guard.py` | `RepeatFailureGuard` (#976): session-wide count of identical failures, keyed on the call's fingerprint (tool plus exact arguments; only a one-line bash `command` is normalised, dropping extra unquoted spaces and output-only redirects such as `2>&1`, so whitespace-sensitive arguments like edit text stay distinct) and a digest of the failing result (exit code plus output). Steers with a specific note, then refuses the call before execution (in `ToolRunner._execute_timed`, so sequential and parallel calls alike), then requests a wind-down; emits `repeated_failure` events. A success forgets the call, a changed result restarts its count, a successful possibly-mutating call re-arms every entry for one more real attempt, background work or a detached launch within the last 5 minutes suspends blocking (failures still count, and when the suspension ends every entry is re-armed), a call whose outcome may depend on time or outside state (`depends_on_time`: waits, network, process/port/service probes, timeouts, tools not known to be workspace-only) is steered toward one bounded wait but never refused, nested `code_cell` calls count once per cell, access refusals are not counted, a mutating success cancels a pending stop, and the terminal tool is exempt. Thresholds: `AgentConfig.repeat_failure_*`. |
| `tool_runner.py` | Executing direct, discovered and code-cell bridge target calls through permissions, hooks, validation, memo, ledger, output shaping/buffering and events. Rechecks parallel eligibility after hooks. `PARALLEL_SAFE_TOOLS` lives here and the fan-out is bounded by `AgentConfig.max_parallel_reads`. A successful result with `ToolResult.ends_turn` (default off) sets `ended_by`; `loop.py::_ended_by_tool` then ends the run as completed, without the completion gate, the rigorous critic or another model call. |
| `metrics.py` | Per-turn model latency, tool latency and wall-clock, compaction and checkpoint time, cache-hit rate. Rolls up onto `AgentResult.metadata["metrics"]` and emits one `turn_metrics` event per turn. |
| `completion.py` | The `task_complete` gate: acceptance contract, side-effect sweep, verification, and the yield-breaker that stops it livelocking. Records approved self-checks as `passed` only for execution- or assertion-class verification commands run and examined in that attempt, otherwise `no_evidence`; inspection-only commands, tool results and workspace changes do not qualify. Passes the run's latest execution-class bash outcome (`latest_execution`, read from events) to the verifier, which rejects inspection-only verification offered over a failed execution outside readonly mode. It also notes a file-edit tool call after that execution; only this run's edits count, since a session's trail spans its earlier turns; the verifier then refuses, once per run, a completion that offers no execution- or assertion-class check, since the latest check predates the final edit. `record_unexamined_rejection` counts refusals for unresolved criteria, invalid summaries, unavailable baselines, policy denials, raised answer-check hooks, and unreachable or unclear LLM verdicts without locking out the same commands. Failed checks and explicit judge rejections still constrain resubmission. Rejection feedback over 6 KiB (a failed check's full stdout/stderr) is stored in the session buffer and enters the conversation as a head+tail buffer stub. |
| `termination.py` | The run-scoped terminal-tool strategy boundary, plus the adapter that preserves the default `task_complete` gate. |
| `collection.py` | Structured collection requests/reports, the child coordinator and completion gate, sibling trace linkage, and the collection-worker tool ceiling: trusted effect provenance plus profile/request/network/permission intersection. Buffer grants use the context owner's selected-storage reference discovery and the existing scoped buffer view. These are guardrails, not confinement. |
| `modes.py` | Run postures. The presets that map one `mode` onto a coherent gate set. |
| `rigorous.py` | `RigorousAgent`: plan → execute → critic, with repair rounds. `create_agent()` picks between this and `DefaultAgent`. |
| `verifier.py` | The completion gate. Decides whether `task_complete` is accepted, including refusing, before verification commands, a summary that claims a missing file the session never wrote (`claimed_written_files`; the write record comes from `completion.session_writes`). Excludes fork-inherited messages from judge evidence and reports their count, source sessions and derived compaction-summary count; verification commands observe the current environment. |
| `shell_syntax.py` | Shared quote, escape and Bash separator annotations for permissions, evidence segment splitting and read-only inspection. Raw permission refusals remain independent of comment interpretation. |
| `evidence.py` | Two independent classifications of a shell command: whether it can actually fail (a check that cannot fail is not proof), and whether it writes anything (`is_side_effect_free`, which gates concurrency at the gate). Close to opposites in practice — the commands that prove the most are the ones that write. |
| `contract.py` | Acceptance criteria derived from the task statement, pinned across compaction. |
| `side_effects.py` | Sweeps agent-started background processes before verification. Tracks each launch by its process group — the command text is a fallback, since a process can rename itself — and re-probes after every signal so absence is confirmed rather than assumed. A bash launch is any unquoted single `&` outside a heredoc body (`a &`, `a & b`, `(a &)`, `&` on an earlier line of a script), not only a trailing one. The fallback `pgrep -f` pattern is the regex-escaped literal start of the launch's argv, flags included, split quote-aware, taken from the last backgrounded command, and cut before redirections. Reports name a launch by its command words, not the escaped pattern. A launch no probe ever saw is reported as "not found", never as stopped. |
| `permissions.py` | `PermissionEngine`: allow/deny/ask per tool, path, and command, plus the canonical file-write tool classification consumed by the side-effect ledger. Normalizes path spellings against the workspace and explicit command cwd. Screens original and joined continuations without treating in-word hashes as comments; allow prefixes must match both forms. Incomplete tokenization requires approval while detected dangerous commands still refuse. Guardrails, not confinement. |
| `path_identity.py` | NFC normalization followed by unconditional casefolding for deny/ask patterns and operands. Computes lexical and physical operand forms once before rule matching; uses no filesystem case probe and intentionally over-denies distinct case-sensitive files. |
| `approval_outcome.py` | Shared approval outcomes and `ApprovalRequester`; task-local `approval_requester(identity, engine)` attributes native child asks and restores enclosing provenance, without granting authority. |
| `sessions.py` | On-disk session store with locked, atomic `meta.json` writes. Project root detection walks ancestors using `git_layout.py`, the filesystem-only checkout check also used by reconnect example initialization. |
| `session_fork.py` | Context-only fork planning and read-only preview over a selected native checkpoint. `inherited_sources` collects provenance (invalid markers become unknown); `mark_inherited` marks derived history as stale with sorted multiple sources. Validates a terminal source, moves an inclusive message index back to a complete tool batch, binds source-file digests and historical references, and discards inherited candidate/check state. Marks retained messages as stale history naming the immediate source and keeping earlier sources in sorted `source_session_ids` plus any `derived_from` marker for exclusion from completion evidence, without changing source bytes or digests. Preview supports opt-in cross-project selection and revalidates the source without execution; admission and artifact inheritance are explicitly unchecked. The runner builds resumed context and inherits artifacts after ordinary admission, where either step may still refuse; it skips source recovery and captures a fresh workspace baseline. |
| `session_publication.py` | Opt-in durable metadata policy for verified-flow publication: a retained common lock, external policy registry and metadata head reject missing or replaced records. All shared SessionStore writers honor that policy; check-enabled flows keep it through terminal publication and reconciliation. |
| `events.py` | Append-only JSONL event log, crash-safe. |
| `session_records.py` | Shared bounded, no-follow session record access. `BoundedSessionRecords` accounts for aggregate reads, including failed attempts, across a projection or support summary. Authorized native selection retains existing project/name semantics while resolving through this reader before workspace/lease setup; exhausted metadata allowances refuse. Recovery and replay then read metadata, checkpoints and events through that retained directory binding, with separate full-snapshot allowances. |
| `buffer.py` | Session buffers holding large tool output and compacted history. The in-context stub previews the head and the tail (8 + 24 lines; 4 + 36 for a failed call, whose error summary sits at the end), at most 3,000 characters, with a marker naming the omitted line range and the `buffer_slice`/`buffer_grep` call that pages it. When the kept lines are too long for that budget the preview splits by characters instead, and the marker counts every omitted character and gives the exact `start_char`/`end_char` range. An output is spilled only when its stub is smaller than the output itself (`stub_saves_space`); under a pressure-shrunk threshold a short output stays inline. Payload/descriptor publication, backups, rollback and resume copies use held no-follow directory descriptors and checked bindings; byte writes handle short progress and refuse stalled writes. The storage transaction stays in this owner. Descriptor reads revalidate regular-file size and digest; confirmed pruning survives resume and exact sibling reconciliation before verification limits. Unexplained missing payloads retain uncertainty when unverified. Legacy `.txt` captures retain observed bytes and unknown capture provenance. |
| `session_artifact_resume.py` | Native resume's authorized artifact inheritance: carries the facade's retained source-directory binding through discovery and buffer-owner copies, rebinds selected-source capture facts and canonical typed child storage, and asks SessionStore to publish bounded metadata-only inheritance. It preserves producer lineage and failure/pruning facts without changing the original session or weakening digest checks. |
| `artifact_read_model.py` | Versioned, bounded read-only artifact descriptor and selected-session projection. Adapts summary, transcript, buffer and flow owners without write, repair, execution or authority; carries producer/storage identity, media type, recorded/observed digest and size, redaction, completeness, source/view omissions, availability/integrity and retention policy. |
| `ownership_read_model.py` | Versioned read-only ownership projection for one session (#376): recorded owner liveness, retained workspace leases, queue entry/claim and quarantine, capacity slots, recorded runtime children, bounded editing-worker inventory, waiting reasons (queue, quarantine, approval, quota) and reconciliation status/blockers/retained ownership. Takes no lock, writes and signals nothing, probes no process beyond the row's own owner check; names only the existing `garuda runtime recover` path and never performs it. Unreadable records stay `unavailable` and make reconciliation `unknown`. |
| `child_result.py` | Versioned native child-result envelopes, accepted schema provenance, bounded inline delivery, parent-buffer publication and size/digest-checked reference resolution. The runner snapshots validated envelopes before hooks, retaining semantic facts independently of summary rendering. Referenced values carry the common artifact descriptor while pre-descriptor version-1 references remain readable. Failed publications share a stable unavailable capture adapter across live delivery, inspection and inheritance, without inventing a payload reference. |
| `bootstrap.py` | One-shot environment probe folded into the first-turn prompt. |
| `subagent.py` | `run_editing_workers(requests)` admits a bounded programmatic batch before launch, runs a TaskGroup, preserves result order and cancels siblings on child exceptions. Ordinary `run()` remains sequential. Forked child runs, capped by the parent's effective permissions (`DelegatedPermissionEngine`) and admitted tools. Captures a child-scoped workspace baseline and attaches authoritative changed-path evidence or an explicit unsupported/error attribution state. |
| `editing_fanout.py` | Trusted model fan-out exposure gate, call validation, per-task delegation and per-candidate integration permission evaluation, pre-launch spend check with refusal causes, ordered typed receipts bounded by output space and buffer threshold, and optional checked in-order integration. Integration entries omit stale receipt state and pass through the service's `rebase` evidence. Ordinary exception groups become batch failures; cancellation propagates. |
| `editing_worker.py` | Opt-in `EditingWorkerService` and bounded `LocalEditingWorkers(max_concurrent=1)` (1–8): detached snapshot repositories, independent lease/capacity identities, typed child results and patch provenance. Admission exempts only this instance's live admitted/running siblings after recovery; uncertainty and foreign siblings still block. Integration stays exclusive with all runs and other integrations, uses the existing worktree checker, rebases disjoint stale siblings over this instance's integrated tree lineage, and refuses changed candidates or other stale destinations. Capacity-full admissions settle only with store-read proof that ownership was never acquired. Cancellation retains uncertain ownership. Settled integrated or unchanged terminal repositories retire through `workspace/editing_workers.py`; retained receipts and patches remain, a later cleanup prunes fully retired receipts, and recovery never replays candidates. |
| `action_memo.py` | Session memory of what has already been asked, so a repeated read is answered rather than re-run. While the first result is still intact in the live window (`ContextManager.holds_tool_result`: same call id, not pruned, same text), the answer is a short `[unchanged]` pointer to it; once it was pruned, summarized or rewritten, the full cached text is served again and becomes the new live copy. A pointer never outlives its target: the condenser pass that prunes or summarizes the original away (`condenser.retire_orphaned_pointers`) rewrites the pointer to say the result is gone and to re-run the call. Filesystem reads stop being memoized while a background task is live — it writes between calls, and no call marks that. `bash_background` reports settled capture/process groups so caching resumes; a raw `cmd &` (including `cmd & other` or `&` on an earlier line of a script) reports nothing, so it suspends caching for the session. A call nested in a code cell gets the cached body verbatim, with no pointer and no `[cached]` note, because a program cannot read the transcript. |

## `tools/` — what the agent can do

`protocol.py` defines the contract (`ToolContext` in, `ToolResult` out) and the
conservative `ToolEffect` vocabulary. Missing declarations resolve to `UNKNOWN`;
collection policy trusts declarations only from actual built-ins or an exact MCP
tool authorized by the user-owned global config. Project tools cannot self-bless.
`registry.py` + `__init__.py::build_toolkit` assemble the set a profile asks for.
The MCP manager also admits a read-only context tool when the user-owned global
entry opts into `context_access`. It follows the existing direct/lazy tool path
without another connection or workspace command. `mcp/content.py` projects
bounded resource/prompt text and metadata as untrusted data, with provenance,
explicit omissions and `artifact_source` facts for the shared artifact owner.
Upstream completeness and omitted source bytes remain unknown. It also turns
a `tools/call` result into a `ToolResult`: images go to `ToolResult.images`
(bounded by count, type and `image_read`'s size cap), other non-text blocks
become short placeholders.

`code_cell.py` is an explicitly selected mutating Python tool: validates cell
inputs and budgets, exchanges bounded JSON with the worker and returns only the
selected result/output. `ToolRunner` supplies its invocation-scoped bridge and
records cell/nested provenance without adding intermediate TOOL messages to the
model context. `workspace/cells.py` owns the stdio protocol and process-group
lifetime; `workspace/sandbox.py` and `sandbox_policy.py` admit only a scratch
bubblewrap namespace; `workspace/docker_cells.py` owns disposable cell containers
for both Docker environments. No existing Environment method or workspace image
acquires a Python dependency. Unsupported environments refuse before launch.

Execution: `bash.py` (a command that backgrounds something also records the
process group it leaves behind, so the pre-completion sweep has an exact handle
on it, and a plain `sleep N` of 10 s or more gets a hint to wait on a
background task instead, when background tasks are usable), `background.py`
(`task_output` `wait_seconds`/`until` blocks until exit, loss of the task, a
regex match on new output — searched chunk by chunk inside the probe process
under a CPU timer — or a capped, deadline-bounded timeout), `tmux.py`.
Files: `files.py`, `edit.py`, `multi_edit.py` (with `source_version.py`: reads
report a session-, path- and content-bound version token; edits honour an
optional `expected_version`, required under the `tools.options` edit contract
`versioned` (#368)), `search.py` (ripgrep-backed;
grep/glob stop the producer through the Environment once a page plus one
look-ahead line or 512 KiB is captured, keep the producer's exit status via a
marker line so early stopping is distinguishable from completion, sort
output by path (the grep fallback greps a sorted file list), offer an opt-in content-mode `per_file_limit`, window long
lines around the match, and bind `next_cursor` to the search options and a
digest of earlier results so changed scope is refused as stale; glob propagates
find/sort/filter errors and their own diagnostics independently of shell startup stderr),
`diagnostics.py` (post-edit syntax + lint), `language.py` (`lsp` previews/navigation and
`lsp_apply`, present only
when the user's global settings configure a language server, and `lsp_apply` only for a
profile whose tools may write files; see `lsp/`).
Successful write/edit/multi-edit
results expose bounded `metadata["diagnostics"]` with `advisory: true` and
`checkers.syntax` / `checkers.lint`: availability (`null` when unobserved), ran,
SHA-256 source version, status (`clean`, `violations`, `unavailable`, `error`),
duration in milliseconds, reason, bounded details/diagnostics and completeness.
Source digests use `Environment.read_bytes`; an observed change during checks
invalidates results with `error` / `source_changed`. Disabled, unsupported and
syntax-blocked checks remain explicitly unavailable. Clean tool text stays quiet.
On violations, edit/multi-edit can check their known pre-edit content through the
same fixed checkers (up to 64 KiB). Per-diagnostic attribution is introduced,
preexisting or unknown; incomplete/failed baselines and ambiguous locations stay
unknown. Whole-file writes have no baseline. External commands still use
`Environment.execute`; JSON/YAML retain their existing in-process parsers.
Python compiles source bytes for both the current file and the retained
baseline. It accepts source encodings recognized by Python and reports
compiler-only syntax errors without executing the file or writing bytecode.
These results are advisory ToolResult metadata, not persisted acceptance receipts;
project commands and verification remain with their existing trusted owners.
`files.py::ReadFileTool` keeps raw/range reads as the default; `outline=true`
requests Python AST metadata from `context/outline.py` after the same
`Environment.read_file` call. It never launches an interpreter in the workspace.
A leading UTF-8 byte-order mark is accepted for parsing and stays in the source digest.
Outline and offset/limit are mutually exclusive; unsupported syntax/languages or
an oversized outline return an explicit fallback without source or partial outline.
Reading: `documents.py`, `image_read.py`. CSV spreadsheet reads count complete
records, preserve quoted cells in tab-separated output, and mark omitted rows
after the positive `max_rows` limit.
Network: `web.py` — SSRF guard, redirect re-validation, and pinned-IP connect. `browser.py` — the opt-in `browser` tool (#979): the global-only `browser` setting (loopback bridge URL, project entries ignored), a proxy-free bridge client with typed errors, per-session bridge names closed with the run through `agents/setup.py` and `OwnedRunResources`, bounded and redacted results, and screenshots in a private temp directory. Its read/act split lives in `core/permissions.py` (`PermissionEngine._decide_browser`).
`web_fetch` heads its text with the delivered response's provenance (final
URL after redirects, status, charset and its source, retrieval time,
Last-Modified or `unknown`, body bytes and SHA-256, completeness) and returns
it as `metadata["web_source"]` plus an `artifact_source` capture;
`web_search` names its single provider (no fallback) in `metadata["web_search"]`.
The same source record includes heading-delimited character ranges and per-section
omission evidence, plus each vetted redirect's URL/status (at most five redirects).
`web_store.py` owns opt-in rendered snapshots (`retain: true`), isolated by session
in a bounded process-local LRU. `web_fetch` accepts `ref`, `section`, and `offset`
to read them without network access, plus `sections_from` to page the visible
inventory in windows of up to 16 titles/ranges with a next cursor. Missing or
evicted references fail closed.
Dashboard grounding saves the shared source header and carries `web_source` on its
existing `Source` record; `_blocking_fetch` retains its bare `(error, text)` contract.
Agent-facing state: `todo.py`, `goal.py`, `contract.py`, `task_complete.py`.
Collection: `collection.py` — trusted parent `delegate_collection` and internal
child-only `submit_collection`; neither is registered as an ordinary built-in.
Large output: `buffer_tools.py`, including legacy line retrieval and byte-bounded
exact character frames with optional child-result receipt validation. Discovery: `discovery.py` (token-lean MCP),
`project_loader.py` (opt-in `.agent/tools/*.py`). Delegation: `subagent.py`; `editing_fanout.py` adapts the run-scoped
`fan_out_editing_workers` tool with service-bounded schemas. It is inserted only
by shared run assembly, never resolved through a profile tool name.

`debug.py` exposes explicitly selected `debug_launch`, `debug_inspect`,
`debug_variables` and `debug_control` tools. Variable rendering is mutating
because debugpy can execute user repr methods; basic inspection is read-only.
Presets and unrestricted default toolkits exclude them. The tools unwrap health
monitoring before requiring an exact local backend and distinguish the run
deadline from adapter reply/stop timeouts, which retain owned sessions.
`runtime/debug.py` defines the `DebugService` boundary and owns session identity,
stop-scoped handles and bounded inspection; `runtime/debug_adapter.py` owns bounded
DAP framing, capabilities, events and captured output. Only `LocalEnvironment`
creates the service and launches its adapter using the harness Python with
separately installed debugpy. No new interpreter requirement reaches other
environments. `runtime/process_session.py` anchors a POSIX session with an
identity-bound supervisor and kills/verifies all its process groups, including
debugpy's separate debuggee group. `agents/setup.py::reap_owned_processes` feeds
cleanup uncertainty into the existing session quarantine path across entry points.

## `workspace/` — where commands run

`protocol.py` is the `Environment` interface every tool talks to, including
`read_bytes` for image/document reads under the backend's file-path policy. Implementations:
`local.py`, `docker.py`, `remote.py`, `tmux.py` (persistent panes with marker
polling), and `attached.py` (kind `container`: `docker exec` into a
running container Garuda does not own, rooted at its working directory, `bash`
or `sh` as the image has, non-login; writes stream to the exec user's redirect
so files keep owner and mode), selected by `factory.py`. Managed tmux panes use Bash without startup
files, disable history expansion and avoid user history files. Safely quoted
`eval` framing keeps completion markers outside user comments, so only raw-key
requests (`marker_polling: false`) need smart-mode history approval in
`core/permissions.py`. `parse_tmux_version` gates pane start on tmux 3.2 or newer. A timed-out command
keeps the output it printed and gets a `Command timed out after Ns` note on
`local.py`, `docker.py`, `remote.py` and `attached.py` alike, with exit 124 and
`truncated=True`. The container backends share `exec_wait.py`: it drains the
pipes into buffers whether the in-container `timeout`, the client backstop or
the busybox process-group kill ends the command, and reports a 124/137 exit as a
timeout only when Garuda's in-container `timeout` wrapped it and the command
used its whole budget.

`file_writes.py` owns local UTF-8 validation and sibling-file publication
(flush/fsync/replace, existing mode and symlink referent preserved, failed staging
removed), normalizes symlink loops to ELOOP, and falls back to an already-encoded
in-place write for an existing writable regular file only when staging creation
fails with EACCES/EPERM/EROFS. The fallback can lose data on mid-write I/O failure.
Sibling `.garuda-write-<hex>.tmp` files are visible during staging and may survive
SIGKILL. `local.py` retains original text line endings and settles write threads
before returning cancellation. `uploads.py` owns host staging and cleanup for
both Docker environments' `docker cp` writes, including encoding/transfer errors.
Container destination writes keep their existing Docker CLI semantics.

`sandbox.py` / `sandbox_policy.py` build the OS sandbox (bubblewrap on Linux,
Seatbelt on macOS) — read the `sandbox_policy.py` docstring before touching it, it
records which confinement actually holds. `shell.py` is the opt-in persistent
shell; cancellation signals its live process group, reaps the shell and closes
its pipes before another command can run, with fresh state on the next call. It retries incomplete cleanup and
closes retained pipes after leader exit without signaling a reusable process-group
ID. `settlement.py` retains launch/cleanup ownership through repeated cancellation
for both persistent and stateless local commands. `protocol.py` also defines
`WorkspaceAccessDenied`, distinguishing policy refusals from OS permission errors.

`editing_workers.py` owns bounded local editing-worker inventory and repository
retirement (#384). It returns at most 128 receipts belonging to the inspected
session and reads at most 64 KiB per receipt, without locks, Git or mutation. Discovery visits
the shared store to attribute receipts; only the selected session consumes the
128-receipt bound. Incomplete inventories have unknown omitted counts.
Receipt-less empty directories and unpublished admission metadata are reported
as removable orphans; unknown non-empty leftovers remain retained. Cleanup checks
recorded parent/worker bindings, inode identity, child settlement and positive release
records from lease/capacity owners. It hashes actual content through the
existing bounded snapshot owner before taking global lease/capacity locks, and
retains commits, index changes, extra refs and untracked/ignored data. The locks
cover only the released recheck, intent receipt and atomic repository rename;
descriptor-relative deletion runs after they are dropped. `discard-worker`
waives only content retention and requires released parent ownership. Receipts
and candidate patches for retained workers survive removal; a later cleanup run
prunes fully retired receipt directories. Worker recovery and retirement run
off the event loop and settle their threads before propagating cancellation.
Quarantine clears completed-removal markers while preserving removal intent;
pruning skips uncertain receipts even when they still claim removal.
Storage creates missing ancestors as `0700` regardless of umask. Readers require
privacy at the worker root and receipt directories, retaining no-follow ancestor
traversal and naming refused paths. Missing or ambiguous records, legacy
receipts and unproved descendants remain retained. No ownership is stolen or
released by this service; non-local workers and concurrency remain unsupported.

`paths.py` and `health.py` are path
safety and liveness for text and binary reads. `executors.py` records each
tmux session and docker/remote container before it starts (tmux socket and
session name; docker endpoint and container name) and forgets it after a clean
stop, so dead-owner reclaim can demand proof that it is gone (#730). An attached
container is recorded with `owned: false`, its id and start time; it is proved
stale once gone, replaced, stopped or restarted, and its hint never removes it. `lease.py`
issues mutating-workspace leases (one live mutating owner, read-only sharing,
expired holders retained after parent death without descendant-cleanup receipts,
read-only registration preserving prior bindings, issuing-owner release removing
ordinary holders, pid/start identity/process group/epoch via `runtime/ownership.py`,
creator identity proved before publication, existing-session reacquisition refused,
heartbeat/release bound to the issuing instance/process and full retained owner,
workspace and mode (copied epochs and forked/ambiguous handles refuse),
`validate_issued` checking existing authority under the lock without renewal
for delegation/borrowed admission,
recovery-facing inspection retaining expired/dead-parent ownership until explicit
removal (runtime and project-key recovery refuse before changes),
corrupt/symlinked/future-version leases fail
closed, user files never touched; storage through `runtime/strict_store.py`:
owner-only, no-follow lock, atomic fsynced writes) plus worktree isolation
keys. `confined_acp.py` (C.8a) proves the boundary for readonly ACP runs before adapter launch, and decides the opt-in separated tier (`readonly_tier`, #1137: a throwaway copy on the host, not confinement).
The preflight checks the selected workspace and `.git` are unwritable, scratch is writable,
the user is not root (it is the invoking user, 65534 only for a root Garuda, so a private
workspace stays readable; the probe lists it) and no socket, home or credential store is mounted. The adapter
runs in the user's image with the workspace mounted read-only at `/workspace`.
An absent image or failed proof returns `workspace.readonly_unenforced`.
After proof, `interfaces/runtime_cli.py` attaches the broker's readonly ACP
policy to the confined adapter. It audits one-time inspection approvals and
denials by ACP tool kind in session evidence and the ACP trace.
`no_edits.py` (C.10) builds a bounded, no-follow manifest of the workspace (ignored files,
modes, symlinks, change times) and the repository's refs, HEAD, hooks, config and staged
entries. Any difference or incomplete comparison withholds outputs.
`worktrees.py` (B.5) decides where a session edits — `shared`, its own
linked worktree on `garuda/<session>` (create-only branch, sanitized Git,
source HEAD and dirty fingerprint recorded, uncommitted source edits not
carried over) or `auto` — and `run_agent_task` calls it before the lease so the
lease, baseline and delta bind to that directory; a refused launch discards
the new worktree and a resumed session returns to its own. `merge_session`
(`garuda sessions merge`) locks integration per repository, snapshots the
worktree, previews with `merge-tree`, writes the merged tree to a scratch
directory, runs each required check in Docker against it read-only (no check
or no Docker refuses; a tree change voids the evidence; a failed check's
`WorktreeError.check` carries its redacted output tail; containers carry
`acceptance.check_labels` for the merged session, so `runtime recover` can
remove one a killed merge left), revalidates the
destination and publishes only `refs/garuda/integration/<id>` by
compare-and-swap. A worktree is a separate place to edit, not confinement. `runtime/capacity.py` holds one finite slot pool per
runtime (`native`, `claude`, `codex`, …) shared by every launch through
`WorkspaceLeaseGuard`; ceilings come from `capacity:` in the global settings,
and a key without one is not limited. Reusing a capacity holder id refuses
live/unknown ownership replacement; undelegated exact-owner retries are
idempotent, and release validates the full owner identity and epoch.
`runtime/keep_awake.py` holds the optional `flows.keep_awake` sleep inhibitor
(global `settings.yaml`, off by default): one refcounted `caffeinate -w` or
`systemd-inhibit` process per Garuda process, entered by `FlowRunner.run`,
`FlowRunner.rerun_checks` and the checked usage-limit wait, released on every exit path; best effort only.
`runtime/lineage_scope.py` holds the lineage token of one flow run without
`--check`: `FlowRunner.run` enters its run scope, each step launch records
itself (a Docker or native launch is marked unscanned), and
`acp/client.py` `child_environment` adds the token to every ACP harness's
`GARUDA_OWNER_LINEAGE`. Outside a scope it changes nothing.
`runtime/managed_harnesses.py` holds the optional `harnesses.managed_versions`
store (global `settings.yaml`, off by default): `garuda runtime install`
(`npm install --prefix` per version plus a `current` pin), the launch
resolution `acp/catalog.py` calls (flow admission, then pin, then `PATH`), a
new flow's `harness_admission` and hold file, and pruning of versions nothing
pins or holds. Flow steps enter it through `launching()` in `flows/launch.py`
and `runtime/role_worker.py`.
`runtime/tree_cleanup.py` holds the optional `runtime.tree_cleanup` guardrail
(global `settings.yaml`, off by default): `AcpProcess.close` freezes the
harness's descendants found by parent pid, kills those outside its process
group by pid plus start time, and reports survivors; `AcpRuntime` copies the
report to the step session (and so the flow receipt) and records survivors for
`garuda doctor`. Not part of any closure proof.
`runtime/capacity_loan.py` lends an actually issued live reservation to one
planned native or confined ACP consult child. The standard workspace guard borrows that slot
instead of reserving again. Private object origin, process identity, stored
owner/epoch, runtime and child id must agree; foreign/forked/copied authority
refuses. A source-free durable loan marker blocks every ordinary or fresh-store
release until the live issuing owner finalizes the completed loan. Unknown
cleanup retains the marker and quarantines the outer request. Abandoned loans
remain for explicit operator cleanup; no automatic recovery/reclaim is claimed. `run_agent_task` acquires the mutating lease for the workspace
before resolving the environment, heartbeats for the whole run, and releases
last (also on cancellation) — concurrent `run_agent_task` runs on one workspace
are refused, never interleaved. The interactive paths that call `agent.run`
directly — CLI chat, dashboard chat, SDK `Conversation` and recipes — hold the
same `WorkspaceLeaseGuard` for their whole life (read-only for a `readonly`
posture), race each turn against its heartbeat, and release last on close.
`diff.py` holds the git mechanics of the authoritative delta: baseline
commit/status/fingerprints, per-file added/modified/deleted/renamed/untracked
with preexisting dirt flagged separately, bounded diff text recoverable from
disk, and ACP hints reconciled against filesystem truth and never applied. It
reads `git status --porcelain=v1 -z` and `git diff --name-status -z --relative`
scoped to the workspace (so quoted, non-ASCII, and space-padded names and
repo-subdirectory workspaces map to real files), hashes symlinks by link text,
never opens FIFOs/devices, and raises on any git failure for a repository
baseline rather than reporting an empty delta. A non-repo workspace records an
explicit `unsupported_nonrepo` baseline.
`diff_excerpts.py` projects that session delta into review patches: at most
200 named files, 4 KiB of rendered excerpt contents per file and 32 KiB
altogether, including UTF-8 JSON/HTML escaping (packet metadata is additional).
`evidence.review_diff_evidence()` requires the candidate session's recorded
host-backed baseline; missing, remote or unreadable evidence stays unknown.
Patches compare its baseline commit with the candidate (including committed,
staged, deleted and untracked work); files dirty at session start are labelled
because fingerprints cannot subtract their preexisting text. Rename excerpts
include both paths. Git's binary files are named without showing a patch;
counts measure generated patch bytes, not binary payload sizes. File and byte
omissions are exact when known; a cut manifest or failed read leaves aggregate
byte counts unknown. Rendered-byte counts are separate from patch-byte counts.
Untracked symlink excerpts and ambiguous Git output remain unknown. The shared
context redactor scans captured text; a match withholds the whole excerpt,
marks its row `redacted` and counts its patch bytes as omitted. This is
best-effort pattern detection, not a secrecy guarantee. Git runs through
`diff.py` with external diff/textconv disabled, spooling to temporary host
storage outside the workspace to count
without holding the full patch in memory. These are view limits, not a disk
or Git computation limit. No workspace interpreter is added. The flow adds
these excerpts to the existing packet digest; check receipts stay out because
acceptance checks run after review settles.
`flow_evidence.py` is the parent-baseline store for check-enabled flows. Under
a retained mutating owner, its supervised worker captures bounded, immutable
attempt boundaries and a cumulative manifest; reads validate the baseline and
each referenced segment. The caller must prove complete step-attempt coverage
and descendant closure before using that manifest. The manifest is necessary
evidence for public flow checks, not an independent verification verdict.
`flows/verification_records.py` keeps the original parent phase intent,
including frozen source identities, and candidate-bound verdict commitment.
It checks terminal results against the real acceptance record owner; a missing
receipt cannot become a pass. The flow engine finalizes public `flow run --check`
and authorized `build-review` checks under its retained lease. A protected
completed flow is read back only if its commit, terminal receipts, and parent
publication agree. Unfinished phases are classified read-only; resume refuses
uncertain or incomplete publication without replay.
`flows/interruption.py` proves an interrupted unchecked attempt's processes
gone after Ctrl-C or SIGTERM: it refuses an unscanned launch, then re-scans
for the run's lineage token with `runtime/ownership.py` `token_scan` for up to
two seconds. `FlowRunner._settle_interruption` turns a proof into a `stopped`
`flow.interrupted` receipt and anything else into a `quarantined` one. It
never signals a process.
`flows/lookup.py` resolves, lists and shows flow sessions (read only) for
`garuda flow show/resume` and `garuda.sdk.Flows`, with the CLI's refusal codes.
`flows/trajectory.py` is the read-only study view of a flow run behind
`flow show --json` and `flow export`: the journal, every attempt in launch
order with its receipt identity and timings, and each step session's record,
usage (metered and adapter-reported, never summed) and persisted ACP events.
It never exports a native transcript.
`evidence.py` is the shared session boundary over it. `host_backed()` is the one
workspace-kind classification: `local`, `sandbox`, `tmux`, and `docker` (host
workspace bind-mounted) are attributable; `remote` and `container` are recorded
`unsupported_nonlocal` with a `baseline_note`; unknown kinds fail closed. `begin_session_evidence()`
persists the baseline before an environment is resolved or a prompt is sent and
returns the loader the verifier consumes; `finish_session_evidence()` persists
the final delta. Entry points that persist a session use it — `run_agent_task`
(CLI `run`, `serve`, SDK `SoftwareAgent`), interactive `garuda chat`, and
dashboard chat — and refuse to start (session marked failed) when the baseline
cannot be recorded; a completion whose recorded baseline or delta cannot be read
is rejected by the verifier, and a finish/close that cannot persist it marks the
session failed. The verifier's verdict depends on the delta being readable, not
on its contents: `task_complete` carries no file-change claim to check it
against, so the delta is attached as `workspace_delta` evidence on the
verification event. Unsupported attribution is reported as such, never as an
empty "nothing changed" delta. SDK `Conversation` and `garuda recipe run`
persist no session and run without a baseline (see `BACKLOG.md`). A resumed run
is a new session that inherits the resumed session's recorded baseline
(`inherit_from=`, recorded as `baseline_inherited_from`) only when the workspace
is exactly as that session left it: `finish_session_evidence` records the end
state (`final_workspace_state`: HEAD, status, dirty-file fingerprints), and the
resume's fresh capture must equal it at the same resolved path
(`baseline_workspace`). A pull, a teammate's commit, or a human edit between
sessions, a session Garuda never saw end (SIGKILL), or a dirty submodule/nested
repository (fingerprinted by kind only) falls back to a fresh capture with
`baseline_inherit_refused`, so work nobody can attribute to the session is never
credited to it. A cancelled or failed run records its end state after teardown
(`record_end_state`), since it is the run most often resumed. Known limits,
both toward refusing or narrow: fingerprints hash content, not mode, so a
`chmod` between sessions on an already-dirty file goes unnoticed; a
session-end hook that writes into the workspace makes every resume refuse. `runtime/handoff.execute_handoff(workspace=...)` carries the delta
into a handoff; `garuda runtime handoff --confirm` passes its workspace. The
Generated pack files live in the session store, so they never appear in the
workspace delta.

`snapshot_proto.py` is the A.5 spike (#154); `worktrees.py` builds on it.
`worktrees.rebase_snapshot_patch` proves path-disjoint rebases in a scratch parent
index, rejects new NFC/casefold aliases in file and directory-prefix spellings,
and excludes normalized Git metadata basenames without changing the worker
repository. The snapshot owner captures a work tree (tracked edits, deletions, untracked non-ignored files)
with sanitized Git: no inherited `GIT_*`, no system/global config, fsmonitor
and hooks off, files read without following symlinks and hashed with
`hash-object --no-filters` into a temporary index — never `git add`. The
manifest is compared before and after; submodules, sparse checkouts, custom
filters and symlinked parents refuse. `detached_repository` writes the
snapshot into a fresh repository with its own metadata (for consults);
`allocate_branch` has one winner; `preview_integration` uses `merge-tree
--write-tree`; `publish_integration` moves only `refs/garuda/integration/<id>`
by compare-and-swap; `run_confined_check` runs a check in Docker against the
read-only detached copy.

## `context/` — fitting the conversation in the window

`manager.py` holds history and decides when to act. `shaper.py` caps and shapes
tool output (16 KiB per result by default; larger output is spilled to the
session buffer, and an explicit `read_file` offset/limit/tail window may sit
inline at up to twice that), `condenser.py` compacts (`microcompact` by default) and demotes
pruned history into buffers, `summarizer.py` produces the summaries.
Compaction summarizes dropped fork-inherited inputs separately from untagged
current history, preserves source markers on derived summaries, and carries
inherited summaries unchanged without another model call when no raw inherited
inputs remain. Microcompact keeps independent running notes for the two segments.
`window.py` resolves the window a run budgets against: an explicit
`context.max_tokens`, else the model's `max_input_tokens` from litellm (capped
at 200k, never raised), else 128k. It also keeps the output reserve from taking
more than half of a derived window and scales the summarize threshold with the
prompt capacity when none is set; an explicit threshold above half the capacity
is clamped there. `ContextManager` reports the window and its source on every
`budget` event, and `output_ceiling` clamps the requested `max_tokens` to the
reserve so prompt plus output never exceed the window. A critical re-summary
right after a summary needs about 2k tokens of droppable history (outside the
system prompt, task and recent turns), so a small window whose fixed prompt
sits past the critical mark does not summarize on every turn.
Current inputs retain their summary header even for an empty model response.
Archive pointers attach to untagged summaries (or after the task) and identify
inherited message counts and source sessions.
`outline.py` parses Python on the host and renders qualified definitions,
normalized signatures, decorators, scoped imports and original inclusive line
ranges, numbered as raw `read_file` numbers lines (`str.splitlines`), so a range
covers every line a form feed or Unicode line separator adds. Every definition names its hidden body range; the original source is
explicitly omitted in full, including comments and executable statements.
Nested body ranges may overlap. A SHA-256 identifies the UTF-8 encoding of the
text returned by `Environment.read_file`, rather than claiming on-disk byte
identity. The 32-entry cache stores only rendered metadata/fallbacks keyed by
digest and output settings, never paths, source text or ASTs. Parsing is limited
to 1 MiB of source text; output must fit the ordinary line bounds and 16 KiB
default observation ceiling or no outline is returned. The runner may apply its
smaller live output budget as usual.
`core/action_memo.py` bypasses filesystem-result memoization for outline calls,
so each request rechecks workspace content/policy before consulting the AST cache.
Outline results publish partial `artifact_source` evidence with their source
identity and unknown omitted byte count. Hidden bodies never become complete
source-read evidence; edit tools retain their existing current-content matching
rules and have no prior-read gate.
`state_card.py` is `WorkingState`, the hard-bounded state card assembled from
the side-effect ledger, goal, todos, acceptance contract and checked commands
with their exit codes, rendered deterministically and re-pinned after every
compaction; the model's summary adds only findings, dead ends and why.
`schemas.py` validates the generated `current-task.md`/`handoff.md` files
(versioned frontmatter, bounded fields, unknown fields round-trip, unknown
versions rejected). `pack.py` is the single writer: it compiles both files
deterministically from the state card, session record, and git evidence
(byte-identical recompilation, budgeted briefs that keep provenance), writes
atomically, and refuses any other target. The pack lives in the session's own
directory in the session store, never the workspace (B.3). `RunState` syncs the pack at the
checkpoint boundary and re-syncs after every compaction; resume restores the
persisted working state first, so compaction and restart preserve pack facts.
Context forks retain source task/constraint references and an explicit stale-evidence
notice in the working-state card, even when ordinary working-state cards are disabled.
Source checks, files, todos and narrative are historical references rather than live
fork evidence. `sessions show` projects fork lineage from saved metadata without
recovery, execution or restoration.
`redact.py` validates packs (size, workspace-relative paths, no-reasoning
markers) and best-effort redacts secret patterns (full PEM blocks, tokens,
credential assignments, whose value `_credential_value` screens so prose and
code such as `tests pass:` or `password: str` stay; #870) recursively over every string and key; the writer
scrubs automatically, rebuilds from the scrubbed map, and blocks unsafe
handoffs, while durable repository files are unreachable by construction
(strings in, never paths). `RunState.refresh_state` makes an absolute
in-workspace written path (including one through a symlinked root alias)
workspace-relative before it reaches the pack (`workspace/paths.py`
`workspace_relative`; #1155); the side-effect ledger keeps the raw spelling.

`brief.py` (B.7) builds a bounded, redacted brief of one session — task,
state, changed files, checks (fingerprinted against the tree they ran on and
rendered stale when the workspace differs) and the end of its final output —
and renders briefs in one escaped, line-quoted, data-labelled envelope inside
one shared budget, reporting what it trimmed. `tags.py` resolves `--with`,
`--with-id` and `@name` tags (names only in the current project; another
project only by full id with the user's grant), records the link on both
sessions and writes an immutable, text-free receipt for a cross-project grant.

## `agents/` — profiles

`inspect.show(..., instruction_sources=True)` backs the opt-in
`garuda agent show NAME --instruction-sources` report. Its pure
`instruction_sources.py` helper inventories `AGENTS.md`, `GARUDA.md` and
`CLAUDE.md`, including nested files, contained file symlinks, explicit
instruction references and configured memory paths. Final static prompt
sections determine load status and order; inspection never changes loading.
The resolver retains ignored legacy keys and effective instruction-file
references through inheritance for that report. Foreign front matter is
unsupported configuration; hooks, tools, MCP servers and permissions are
explicitly not imported. Reads are bounded and use no-follow component opens;
directory links, excluded dependency/VCS directories and exhausted bounds are
reported. Unknown prompt/content/semantic-conflict facts remain unknown.

`fallbacks.py` (C.9) walks a role's fallback chain once before start, skipping a candidate only for `harness.cli_missing`, a freshly checked `harness.logged_out`, a proved `harness.limit_reached`, or `role.model_unavailable` from a no-prompt `acp/options_probe.py` probe of a non-final entry (never an unknown login, limit or probe), records primary, taken entry and reasons on the role plan, and refuses with every reason when none can start.

`spec.py` and `resolve.py` (H.1) are the version 1 agent definition and its one resolver: a field table that drives validation, the legacy translation and the `AgentProfile` projection; locations (project, user, packaged; `garuda/`, `user/`, `project/` qualified); bounded no-follow reads contained in each location; `extends` up to depth four with cycle refusal; key-by-key merge, appended or replaced instructions and `tools.add`/`remove`; provenance for every value; and activation that refuses recognized-but-unsupported fields. `compile.py` (H.12a) gives every accepted field its runtime owner and checks budgets (output reserve and margin inside the context window, summarize threshold below it, tool-output bounds), refuses a project switching off a required gate, and narrows Docker limits only downwards. `skills/sources.py` (H.5) discovers skills from project, user (`<global home>/skills`, new) and packaged sources with project-first precedence and recorded shadowing, filters by `from`/`include`/`exclude`, reads each file bounded and no-follow inside its source, and reports advisory `allowed-tools` gaps; legacy profiles keep their project-only sources. `prompt.py` (H.4) assembles the static system prompt as an immutable `PromptPlan` of labelled sections in a fixed order (instructions, user memory, skills, project memory, context pack), with per-file and total character caps and the token budget, trimming only optional memory at paragraph boundaries and refusing oversized mandatory sections for version 1; memory files are read inside the workspace without escaping. Tool settings (H.6) are `tools.preset`, `options` and `subagents`: presets come from each tool's declared effect, `options_schema` on a tool validates its options, `ToolContext.option`/`removed_tools` carry them into execution (including behind `use_tool`), and `core/subagent.py` enforces the allowlist, depth, shared launch budget, single child, and the parent's turn and deadline limits. `output_schema.py` (H.12b) loads, bounds and compiles an agent's final-output JSON Schema at resolution; `CompletionGate` validates the `task_complete` `result` first, allows two repair turns, and fails with `agent.output_invalid` (`TerminalDecision.failure`), while `AgentResult.output` holds only a validated result. `core/child_result.py` turns an accepted ordinary child output into a versioned parent-facing envelope with schema, producer, workspace and inline/referenced/unavailable delivery identity. `tools/subagent.py` renders it into the ordinary tool message, and `ToolRunner` whitelists only that bounded contract into the parent message and event. Large values use the parent-owned `ToolOutputBuffer` only when `buffer_slice` was admitted; reference resolution verifies size, SHA-256 and canonical JSON. Invalid, failed or verification-rejected output is never promoted. `context/notes.py` (H.9, #371) holds reviewed-note proposals (locked, journaled, digest-bound, symlink- and project-checked; accepted notes become labelled prompt sections). Version 2 adds optional provenance with an explicit read-time v1 migration that preserves old digests; identical proposals deduplicate within a root task. `context/note_provenance.py` validates evidence, source versions, supersession and expiry and fingerprints sources through the active `Environment`, without requiring a workspace interpreter. `context/notes_retrieval.py` searches accepted project-bound ledger decisions on demand with a character/result cap and eight source checks; changed/deleted sources, expiry and supersession are stale, unavailable evidence is unknown, and overlapping source paths identify possible conflicts. `tools/remember.py` proposes or performs bounded search; `interfaces/memory_cli.py` owns terminal-only review and `memory search`. Search never accepts notes or changes prompt assembly. The existing project-identity key cannot be replaced silently while notes reference it. `core/project_identity.py::environment_project_path` uses the Docker/remote owner’s mount mapping for scope, refusing an absent mapping; `core/run_state.py` uses it through `NotesLedger.for_environment`, and `workspace/remote.py` carries the optional mapping like Docker. This mapping grants no host-side source reads. `spec_api.py` and `selection.py` (H.8) add `AgentSpec` (a frozen, digest-identified result of pure resolution that hands out copies; `narrow` only tightens) and the operator checks for named selections over `serve`/web; `setup.resolve_profile` is the one pure resolution step before `prepare_agent_run` activates (and closes on cancellation what it started), shared by every entry point and by delegates. `inspect.py` (H.2) backs `garuda agent list/show/prompt/check/new`: pure inspection with every value's source, the static prompt by section (`loader.system_prompt_sections`, joined exactly as a run joins it) and its digest, redaction unless `--raw`, and diagnostics from the shared registry; `setup.static_agent_config` is the one config builder `prepare_agent_run` and `show` share. `load_profile` and `md_loader.py` are thin adapters over it; `migrate.py` backs `garuda agent migrate`. `setup.py::prepare_agent_run` is the shared chokepoint for every entry point.
`loader.py` reads YAML profiles (and records which fields were declared, so mode
presets don't override authored intent); `md_loader.py` + `frontmatter.py` read
OpenCode-style `agent.md`. Built-ins in `defaults/`: `build`, `plan`, `explore`,
`harbor`, `reviewer`, and `investigate` (#370): a read-only investigation scope
extending `explore` whose output schema (`defaults/schemas/investigation-report.json`)
makes the validated report — question, evidence-backed conclusions, sources,
rejected approaches and coverage — the only thing its parent receives through the
ordinary typed child-result handoff.

## Child delta forwarding

`types.py::AgentConfig.stream_subagent_deltas` defaults to false. The SDK's
`subagent_deltas=True` requires `on_delta`; both SDK entry points assign the flag
on every run, including reused conversation configs. `core/run_state.py` passes
the consumer into its constructed runner's `parent_delta_consumer` only when
enabled, leaving caller-supplied runners untouched. `core/subagent.py::_labelled`
wraps child observations with `LiveDelta.source`, `agent` and `depth`, preserving
an existing source so nested calls retain their innermost label. Child config
copies enable forwarding to their own runners.

`LiveDelta` defaults (`source=None`, `agent=None`, `depth=0`) identify the run's
own model call. Child sources are session ids; editing-worker sources equal
candidate ids because `core/editing_worker.py` copies the runner with that child
session id. Concurrent sources interleave by scheduling, with order retained
within each source; SDK callers group by source and scope labelled discard to
that source. The existing model forwarder detaches raising consumers per call
and records the error in that child's log. Terminal run/chat and dashboard
chat assign the flag each turn where previews are enabled (SDK remains opt-in).
`tui.ChatRenderer` groups bounded labelled child tails in the parent's single Live
region; `on_child_event` and `clear_children` retire them synchronously through
`cli.route_child_events`. `tui.suspend_previews` reserves the process-wide terminal
inside `TerminalApprover`'s presentation lock; exiting redraws retained previews
or restarts the spinner. `web/live.py::LiveChat.child_previews/observe_event` own four
bounded child tails with a parent cursor anchor, exposed as `child_previews` by
the chat route and rendered as escaped collapsible rows. Reset/settlement clears
both kinds of preview. Consult and collection forwarding stays excluded.

## `model/` — provider access

`protocol.py` is the `Model` interface. `litellm_model.py` is the real
implementation (streaming, tool calls, reasoning effort, prompt caching, retries).
On Anthropic models it places up to four cache breakpoints: the last tool schema
(only on litellm routes known to deliver it: `anthropic`, `bedrock`, `vertex_ai`,
`azure_ai`; not on OpenRouter, `litellm_proxy` or OpenAI-compatible routes), the
system prompt, the end of the previous request, and the last message;
`streaming.py` is the one accumulator that turns `stream()` into the response
`complete()` would return: fragmented tool calls are parsed only after the
terminal chunk, usage snapshots and `attempt_usage` are kept once, a failed or
unterminated stream falls back once to `complete()` with both attempts' usage,
and `ContextOverflowError` and cancellation propagate without fallback.
Cancellation carries reported partial usage and attempt provenance, including
when fallback is interrupted. The loop records it as `model_call_failed` with
`outcome: interrupted` and live coverage metadata. It
forwards `LiveDelta` text/reasoning (and `discard` before a fallback) to an
optional consumer, detaching a consumer that raises. `complete_streaming()` and
the loop's opt-in `model_delta_consumer` path both use it; without a consumer
the loop calls `complete()` as before. `interfaces/role_execution.py` attaches
that consumer for native TTY `run` output through `interfaces/runner.py`;
`interfaces/cli.py::stream_run_output` subscribes the existing event renderer
only to the root run's events, while `route_child_events` uses inherited child
events solely to retire their transient previews. Auxiliary accounting content
is excluded. `tui.py::ChatRenderer` keeps only a bounded preview tail, refreshed at
most ten times per second: the last terminal-height-minus-one wrapped lines with
Rich, with bounded child lines above the parent, or a single plain line. Dumb/unset
terminals suppress child forwarding, previews and their erase codes. Discard, response assembly, failure and cancellation clear previews.
The completed response renders in full. The run skips printing a final message
that matches one of the eight most recent rendered assistant responses.
`--no-stream`, `--quiet`, JSON, non-TTY and no-edits
output withholding retain the ordinary model path for `run`.
`interfaces/cli.py::chat_loop` attaches the shared consumer on a TTY unless
`--json` or `--no-stream` is selected, draining events through the existing
renderer. `tui.py::ChatRenderer` stops the active thinking status before starting
the preview and restarts it after discard or response assembly, supporting Rich
versions that cannot nest Live displays. The thinking context stops the status
on exit. Like `run`, streaming chat skips auxiliary-accounting `model_response`
content (`accounting == "auxiliary"`); `--no-stream` chat still prints it. Chat drains
events before clearing previews on every turn exit, including errors and
cancellation, and retains its final done panel. ACP does not attach the native
consumer; dashboard chat and the SDK's `on_delta` do. Dashboard `live.py` clears matching chat previews on accepted
`POST /api/chat/<id>/stop` and `POST /api/jobs/<id>/cancel` requests on the event
loop, before job cleanup settles; other chats retain their previews. Turn
admission and owning-job settlement also reset retained text and cursor.
`StreamDelta`
has optional provider terminal fields. `litellm_model.py` emits them even when a
terminal chunk has no content, retains the latest non-null values across trailing
usage chunks, and assembles them into `ModelResponse.raw`. Missing metadata is
reported as `None`; Garuda does not infer it from content, tools, exhaustion, or
the synthetic `done` delta. `script_model.py` carries explicitly scripted
metadata through the same public stream contract, streams reasoning and usage,
and replays a queued `ScriptedStream` exactly, including fragments, a raised
mid-stream failure or a missing terminal chunk.

`usage.py` owns logical-call usage subtotals and coverage. LiteLLM responses and
raised errors expose `attempt_usage`: one `{usage, outcome}` entry per provider
attempt, including failed retries and interrupted streams. `usage` sums known
reported fields once; absent fields remain unknown. Stream snapshots update the
same attempt, and non-streaming fallback adds a new attempt. Original exception
types, retry policy and fallback behavior are retained. LiteLLM-normalized zero
token fields cannot distinguish omitted telemetry from genuine zeros, so those
ambiguous values remain unknown; explicit zeros in raw usage dictionaries remain
known. Cost-only reports survive without token telemetry. The context gauge uses
the last attempt's usage, not the sum of repeated prompts.

The loop records failed calls at its timed model boundary (including recovered
context overflow and final submission); `accounting.complete` records auxiliary
failures. Each emits one `model_call_failed` event per logical call — never a
`model_response`, whose readers treat every one as a real reply — with
`outcome: failed`, known `usage`, `attempt_usage`, and `usage_unknown` listing
fields missing from any attempt. Successful calls carry the same additive
coverage metadata. No per-attempt accounting events are emitted.
`aggregate_model_metrics`, the usage ledger and usage views retain known
subtotals while counting incomplete costs as unknown. Metrics add
`usage_unknown_calls` and ledger totals add `usage_unknown_records` when needed;
these map field names to counts of incomplete calls. Ledger rows retain
`usage_unknown` and failure outcome, and reconciliation uses the existing event
identity to avoid counting a call twice. Legacy models may omit attempt metadata.
The fixed CSV/JSON usage export retains its historical columns; detailed coverage
is available in session events and ledger rows.

`tool_calls.py` parses tool calls and joins streamed fragments without importing
litellm. `governor.py` caps per-provider concurrency; `script_model.py` is the deterministic
test double — prefer it over mocks. `transports.py` is the admission registry
for direct transports: citation, capabilities, double, opt-in test, cost
semantics, and migration notes required; private endpoints never admissible.
Import-time admission checks only the shipped record; that the named integration
test exists is a repository check (`assert_repository_admission`, run in CI), so
an installed wheel without `tests/` still imports.
`config.py` owns role specs/bindings, provenance, compat translation,
collection-narrowing, and `resolve_model_name` (a named model resolves through the
trusted global aliases, so their `api_base` applies); `factory.py` builds one client
per role per run, after `credentials.py` (a static provider-to-key-variable table,
never a LiteLLM probe) refuses a model with no usable credential with
`model.credential_missing`. The
reasoning client owns the parent loop. An enabled collection client runs only
after `delegate_collection`, with its own `ContextManager`, limits, terminal
contract, and sibling event log; ordinary `invoke_subagent` stays on reasoning.
`agents/setup.py::prepare_agent_run` returns `PreparedNativeRun` and is the
single resolution point for every entry point. `plan_agent_run` resolves native
configuration without constructing provider clients or starting tools;
`activate_agent_plan` creates fresh live dependencies from that snapshot;
`agents/native_plan.py` holds that snapshot (`NativeRunPlan`).
`prepare_agent_run` preserves the existing combined API and SDK client identity.

## `runtime/` — harness boundary

`user_timer.py` is one timer Garuda installs for the user (a marked crontab block or
a macOS LaunchAgent, its wrapper and its persisted enablement). Quota recovery and
triggers each describe theirs with a `UserTimer`. `recovery_schedule.py` is
recovery's; what follows describes both files together. It
atomically publishes the owner-only wrapper and version-1
settings under `strict_store.exclusive_lock`, keeps the absolute current Python
entrypoint (including a virtualenv symlink), resolves Codex and operator
authority paths, and owns only the exact marked user-cron block at minute 27.
The wrapper enters through `garuda.interfaces.main`, preserves
`GARUDA_RECOVERY_ROOT`, and passes the absolute selected root to `tick`. Enable,
disable, and status are idempotent; disable publishes `enabled: false` before
cron removal and never signals a live flow. Installation requires readback of
one exact schedule/command for the selected root and an owner-only executable
regular wrapper, refusing symlinks and unsafe permissions. Removal also reads
back before reporting success. Status retains the persisted enablement flag,
reports observed installation separately, and includes a failure `reason`
without calling providers. The recovery CLI reports bounded, redacted subprocess
stderr so an OS crontab refusal remains actionable. Redaction runs before and
after control-character normalization to cover original and reassembled token shapes.
The opt-in `launchd` backend writes a root-derived `com.garuda.quota-recovery.*`
label and exact `0600` plist under `~/Library/LaunchAgents`, with no-follow
checks that preserve existing shared directory permissions. It uses the same
wrapper, verifies its content digest, reads back exact plist bytes and the
GUI-domain loaded job's identity/state before enabling. Re-enable unloads and
reloads the matching job under disabled settings. Disable verifies unload before
deleting only the matching private plist. All launchctl calls go through the
injectable subprocess boundary, with bounded timeouts; there is no plutil or
workspace interpreter dependency. The saved backend selects status/disable;
cron remains the default for enable. Status never launches the wrapper and
reports an unavailable launchctl read with a null job count. Launchctl's
unversioned diagnostic text has no stable API guarantee, so unfamiliar formats
refuse installation verification.
`flows/quota_recovery.default_root()`
uses `GARUDA_RECOVERY_ROOT` for consistent custom-store enrollment; a CLI
`--root` remains a one-command control override.

`runtime/process_supervision.py` owns one prepared Linux subreaper worker from
`runtime/process_worker.py`. Activation follows durable authorization; bounded
stream draining, cancellation and descendant reaping precede terminal evidence.
Stable pidfds identify signal targets, and actual `ECHILD` establishes closure,
including double-forked descendants that leave their process group. This is
process ownership, not confinement. `runtime/private_records.py` supplies bounded
descriptor-based private record reads; reading a record grants no authority.

`runtime/owned_role.py` is the internal Linux role owner implemented for
#330. Its flow adapter freezes native configuration or the selected trusted ACP
manifest, starts the existing runtime facade inside the supervised worker, and
returns `StepResult.closure` only after descendant closure. `role_control.py`
retains the issued parent capability and actual child capacity in the parent;
SO_PEERCRED and start identity bind its private socket to the launched worker.
Capabilities bind the original parent epoch, and resolved capacity policy cannot
be widened by rereading changed settings. The child's logical release cannot
free capacity. Cancellation settles the
subtree, and uncertainty quarantines the retained parent. `role_request.py`
uses closed JSON values rather than executable object serialization.
`role_worker.py` is the fixed worker entry the parent launches; only the parent
can authorize its lease operations. `process_request.py` is the bounded,
versioned request every owned process takes through `process_supervision.py`
(acceptance checks, role workers, confinement Docker calls, fallback probes),
with per-purpose time and size limits that command text cannot widen.

`config_sources.py` scopes source identities to actual parse reads. Owned
preparation retains digests and absent-file observations, then uses an owned
read helper to validate them before activation and after closure. These
snapshots contain immutable configuration. Starter task-file references join
the parent's initial admission validation, but their digests are excluded from
role closure and acceptance authority so requested edits can reach review and
verification. Configuration also listed as a task source remains immutable.
Changed configuration with a complete bound result and proved descendant closure
refuses the result but releases the closed child's capacity. A worker that
dies without a result after the subreaper's ECHILD receipt is a failed step
(`flow.step_failed`) whose lease and slot are released (#723); missing cleanup
evidence, or a worker that asked to retain ownership, still retains quarantine.
A worker whose role pipeline raises `RoleRefused` (`role.start_failed`,
`role.model_unavailable`, ...) reports it as a typed `refusal` result
(`role`/`harness`/`config` codes only), so the step stops with that code and a
checked flow can resume it (#738); a refusal after a quarantine request is
still unproved cleanup. In-process (unchecked) ACP steps get the same result:
`run_acp_task` sets `RoleRefused.harness_closed` when it proved the harness
never started or was closed and reaped, and `flows.launch` returns such a
refusal as a failed result; an unproved one is quarantined by the engine with
`flow.cleanup_unproved`, naming the start failure. `run_acp_task` marks every
failure it raises with `harness_closed` and `close_error` (why `runtime.close()`
raised); a failed turn (`AcpError`) whose close raised becomes
`engine.StepCleanupUnproved`, and the engine quarantines the attempt with a
receipt naming the failure and the cleanup error. In owned flows,
`prepare_owned_step` marks its refusals `harness_closed` (nothing started), and
`execute_owned_role` attaches the attempt's bound closure to a
`flow.authority_changed` refusal raised after the worker tree closed
(`RoleRefused.result`); the engine settles both with a stopped receipt
(`engine.PARENT_REFUSALS`), and quarantines an owned refusal that carries
neither proof.
Source/ceiling and absent-input mutation tests exercise that refusal. Project configuration
and trust-grant reads report their exact bytes to an active source capture;
`freeze_resolved_checks` requires those identities for configured checks, and
the worker rejects changed or newly appeared inputs. The public flow service
uses that request for durable phase admission and final verification publication.
Owned workers
currently refuse live SDK clients, executable project tool imports, and enabled
nested collection profiles. Owned ACP read-only/no-edits roles run in a Docker
container whose lifetime `workspace/owned_confinement.py::DockerRoleOwner` owns
alongside the supervised process tree. Preparation refuses with
`workspace.readonly_unenforced` when no confinement image is configured. Container
absence must be proved before workspace/capacity release; ambiguous cleanup
retains quarantine. Flows without selected checks remain unverified;
public Linux flow checks use the retained parent owner. Browser launch remains
separately gated.

`protocol.py` is the `AgentRuntime` interface every harness implements (native or
external — never place a harness behind `Model`). `events.py` is the normalized
event vocabulary with session/turn correlation. `fake.py` is the deterministic
test double with scripted scenarios; every adapter must pass the shared suite in
`tests/test_runtime_conformance.py`. `registry.py` resolves trusted global
harness manifests (the only place that authorizes an executable) plus
project-level aliases that reference and narrow but never self-authorize; one
instance per job, never process-global. `session_state.py` records a session's
process, work, outcome and verification as four separate fields (a gate pass is
a self-check; `crashed` is derived from the owner's liveness, never stored), with
a mapping table for legacy `status` values. `roles.py` (C.3) turns a `garuda.yaml`
role into one exact plan (runtime, model id, effort, permissions, profile,
config digest, provenance). It maps ACP model, effort and mode to
`session/set_config_option` ids for exact adapter versions in `PROVEN_OPTIONS`,
including Claude Code 0.110.1 and 0.85.0 and Codex 2.9.0 and 2.1.1. Codex quota-bound recovery and consult
forwarding use separate proofs limited to 2.1.1. `harness_mode` checks a named
mode against the role's ceiling and step (`MODE_AUTHORITY`) and otherwise supplies
`DEFAULT_MODES`, which exclude approval-bypassing modes. Before the first prompt,
the adapter checks the version reported at `initialize` and checks each value
against the agent's `session/new` options and its option-setting reply.
`resume.py` (B.7) decides how
`--resume` continues — native transcript, the ACP agent's own `session/load`
(only for adapter versions in `PROVEN_LOAD`), or a new linked session started
from a brief — and refuses a live owner. `session.py` is the unified session
schema (runtime segments, baseline, handoff, cursors) plus legacy migration;
`SessionStore` publishes through the atomic locked meta path, so a failed
migration or write leaves the original readable. `native.py` adapts the native
loop behind the boundary without changing task semantics — imported directly,
never re-exported, so the product boundary pulls no `core` imports into
`garuda.runtime` itself. `handoff.py` is the switch transaction: boundary-only
pause, checkpoint, capture, generate, target start, acknowledged ownership
transfer, with rollback and cancellation returning to one resumable owner and a
typed event per move. `execute_handoff` runs the full flow against real
runtimes with the session store recording prepared/acknowledged/failed, so
success transfers single ownership and target failure keeps the source
promptable. Acknowledgement is one locked write (handoff `acknowledged` plus the
target appended as the active segment); a target with `bind_session` then
binds its child record, the source closes, and only then does an optional `deliver`
send the package as the target's first prompt. A delivery failure is a target
failure (`HandoffDeliveryError`, `target_state: failed`), never a rollback over
the target's changes; `record_target_outcome` records how the owner ended. `recovery.py` classifies restarts from persisted records
(resumable, rolled-back, ambiguous, external — an ACP-owned session the native
loop must not resume; `require_native_resumable` is the check every native resume
path applies; `reclaim_native` is the explicit way back once the target is
recorded stopped), reaps orphan agent children with
verification, appends cancellations at turn/switch/process boundaries, and
never invents success — a bare exit proves nothing. It runs on resume only
(`run_agent_task --resume`, after this run's workspace lease is taken, and
`NativeGarudaRuntime.resume`); a fresh run has nothing to recover. A child is
a signal candidate only when `record_child` persisted it against a known
runtime/session (or `record_prepared_child` persisted it `prepared` for the
prepared handoff's `target_runtime`, kept in the append-only `prepared_targets`) as its own process-group leader together with two process
identities (boot id plus start time from `/proc/<pid>/stat` on Linux; `ps -o
lstart= -o ucomm=` elsewhere — never a name the process can rewrite, such as
Node's `process.title`): the child's and its owning Garuda process's.
Recovery refuses while a retained workspace lease names the session (including
expired/dead-parent ownership without cleanup receipts), or the
recorded owner is still alive, audits the trail and classifies before any
signal, then SIGKILLs the group only if the pid's current identity still
matches and polls (bounded, `REAP_TIMEOUT_SEC`) until it is dead or a zombie.
Gone children are retired `exited`, recycled PIDs `reused` (never signalled),
killed ones `reaped`. Indeterminate liveness, identity, or owner probes,
missing checkpoints, native identity mismatch, or invalid ACP authority
snapshots refuse the resume. This is a guardrail, not a sandbox: descendants
that left the child's process group are not found, and a crash between
`AcpProcess.close` and the retiring write leaves a `live` record that only the
identity check keeps from misfiring. Cancellation audits are best-effort
before the cancel and surfaced afterwards as `CancellationAuditError` (a
handoff cancel cleans up first and ends FAILED when its audit write fails), so
a store outage never keeps work running. The `cancellations` list is audit
evidence that classification does not consume yet. A handoff target is
recorded from launch: `execute_handoff` names it on the `prepared` record and
hands it a `PreparedChildRecorder` (`AcpRuntime.record_launch_with`), which
writes a `prepared` child right after `launch()`, refreshes its identity after
the ACP handshake (a launcher's exec changes the command half), retires it on a
failed start, and is promoted in place to `live` by `bind_session`; a crash
before the refresh leaves a mismatched identity that recovery never signals.
Only `AcpRuntime(store=…)` (or a launch recorder, then `bind_session`) and
`HandoffTransaction(store=…)` record children and switch cancels; `garuda run
--runtime <acp>` and `garuda runtime handoff --confirm` are the production
callers. Without a store or a launch recorder the adapter logs a warning and records nothing.
 `router.py` ranks runtimes deterministically from capability, budget,
 availability, and quality history with logged rationale; unknown costs never
 read free, pins win or fail loudly, and switching needs confirmation at a
 boundary. `selection/`
is the P1 initial-only selector (issue #77): explicit → profile pin → first
trusted deterministic rule → optional classifier (#80) → configured
default → built-in native, with bounded side-effect-free trait detection,
trusted-only task regexes, pre-start validation, persisted rationale, and
startup fallback only on an unchanged baseline. `selection/models.py` holds
the shared types, `selection/scoring.py` parses, sorts and matches rules, and
`selection/facade.py` holds the precedence chain and the single startup
fallback, `selection/constraints.py` detects traits and validates candidates,
and `selection/explain.py` persists the rationale with only routing facts (no
secrets, environment values or full workspace paths). `selection/classifier.py`
makes at most one tool-free, single-attempt call on the collection binding
(the reasoning binding only when trusted global config allows it) over an
approved candidate table fixed before the call, then revalidates the strict
JSON answer; malformed, unknown, low-confidence, incapable, timed-out, or
failed answers use the configured default. The record keeps binding role,
model, input digest, sanitized output, latency, usage, and cost (unknown
stays `null`). The CLI passes one trusted
catalog through selection and launch, so the selected id chooses the executor.
For runs without a role, an ACP startup fallback retains the same session and
can transfer only to native. Role runs use their configured pre-start chain
and surface the selected harness's startup failure. The selector shares no type names
with `router.py` (P2 #49) and exposes no handoff API.

`approval_channel.write_answer(expect_digest=...)` plus the dashboard's `/api/inbox` and `POST /api/sessions/<id>/approvals/<approval>` (D.5) let a person answer any session's parked approval through the broker's file channel, bound to the request digest they saw, with one winner and no direct runtime answer. `web/static/views_activity.js` and `views_run.js` render that model as the Activity list and the run page, and `views_sessions.js` (D.4) holds the session, flow and approval parts they share and the Approvals page. `core/setup_view.py` (F.4) is the Setup view's read-only model: configuration, harness (cached login only) and state diagnostics with copyable fixes, role table, flow list with packaged examples marked and missing roles named, and value provenance. `core/project_aliases.py` validates and reads the atomically published recovery alias epoch under the identity lock; `project_recovery.py` carries prior aliases only through currently verified projects and retains its journal until publication finishes. Usage routes consume these source-free aliases for grouping; ledger/export rows retain original ids, and unfinished/mismatched evidence refuses reporting. `core/usage_stats.py` (F.3) aggregates ledger records over rolling UTC windows without ever mixing units (native calls, ACP turns and left-out snapshots; unknown cost kept apart from known) and writes the fixed-schema CSV/JSON export; it is a report and no routing input. `web/providers.py` (F.2) builds the provider and limit cards from discovery, the cached login conclusions, the limit snapshots and the ledger (known/stale/unknown limits with source and time, active/expired/historical events, version and account flags, observed use through Garuda only) and the refresh that re-runs the documented status reads. `core/conversation.py` (F.1) is the conversation read model behind the run page's Models used panel: ledger rows by work type × harness × model (flow step roles as work types, a labelled session-metrics fallback for pre-ledger sessions), the selected model apart from the reported one, snapshots apart from billable usage, ACP turns apart from calls, lanes, and tag/resume links in both directions. `observability/limits.py` and `acp/limit_probe.py` (E.2) record account-bound limit observations from proved status sources (Codex app-server reads, no prompt) — snapshots replaced atomically, one deduplicated `limit_event`, a local salted account digest — and `LimitStore.decide` says whether an exhaustion may trigger fallback (fresh, same account and version, future reset); nothing else may. `observability/ledger.py` (E.1) is the idempotent usage ledger (monthly JSONL under the store lock, keyed records, schema-only fields, cursors for cumulative sources, retention); `observability/usage.py` feeds it from native event stores (and `settle` reconciles it from the persisted log when a native run, dashboard chat or SDK conversation ends and when a resume recovers a crashed run, and records `fallback_start`), `observability/acp_usage.py` turns adapter usage reports into snapshots or proved deltas, and `model/accounting.py` records the auxiliary model calls (summarizer, buffer_query, contract, verifier, critic) the loop does not make itself, admitting and settling each against the run tree's `core/spend.py::SpendGate` when one is bound. The gate (#405) is created once at the root from `max_run_tokens`/`max_run_cost_usd`, passed by reference to collection workers, native subagents and native consults (including advisors) like the delegation budget, reserves estimated tokens under a lock before every main-loop and auxiliary call, settles reported usage (a completed unpriced call is unknown cost, never zero, and makes a dollar-only cap unenforceable; a call that raised without tokens or cost releases its reservation and counts as failed without usage only for definite rejections (context overflow or integer HTTP 4xx except 408); interruptions keep reported partial usage and known dollars with unknown cost, charging no less than the reservation estimate and counted as `interrupted_calls`; a trailing interrupted active attempt charges at least its own reservation on top of earlier attempts' reported tokens and missing-attempt estimates, with any increase over reported tokens counted as estimated; the whole-call reservation floor still applies; other unknown-outcome failures without usage charge the reservation estimate with unknown cost, counted as `unknown_outcome_calls`; a completed call that reports no token count is charged its reservation estimate and counted as `estimated_token_calls`; calls with reported usage or a successful completion sum tokens per attempt, and attempts without usage, except definite failed rejections, add the largest reported prompt size or the reservation estimate with unknown cost, retaining `unreported_failed_attempts` through checkpoints and inheritance; this lower bound excludes unreported output and never duplicates whole-call failure estimates), emits `budget` events for refusals and the first warning, and ends the run with `spend_limit`. The root runner persists the gate snapshot as session meta `spend_gate` initially and on every admission before sending and every settlement (admission write failure refuses the call; settlement write failure warns and retains the recorded reservation), plus a final segment snapshot; a resumed run with caps starts a gate from the source's snapshot (`SpendGate.inherit`, recorded as `spend_inherited`), crash-interrupted calls are charged their reserved token estimate with unknown cost and retained interrupted-call provenance, and an absent snapshot is unknown prior spend (#407). `core/rigorous.py` creates the gate before its plan phase and binds it around the critic, so plan, build rounds and critic share it; the root runner records the final snapshot as session meta `spend_gate`. The CLI refuses an invalid cap, and either cap on an ACP runtime, before dispatch. `core/read_model.py` (D.3) is the one read model of sessions, queue entries, pending approvals and flows that `garuda sessions --json` and the dashboard's `/api/sessions*` both render (pure reads; unreadable records become visible `unknown`; legacy usage and cost keys stay `unknown`; the validated `spend` block projects recorded native run-tree caps, scope, settled/reserved tokens, unknown-cost provenance and inheritance for CLI inspection and the dashboard's run page and Usage page, with known dollars labelled as a lower bound when total cost is unknown); `web/tail.tail_records` and `routes.sse_frames` stream a session's log with byte-offset event ids so a reconnect resumes exactly. `bg_sessions.py` (D.2) is `run --bg` and the hidden `__worker`: canonical runtime admission uses the shared trusted catalog while retaining the original reference for downstream capability resolution; shared setup also resolves effective roles and records their original harness reference, preserving default-role permissions; the worker checks the queued lane/session against launch arguments, effective garuda.yaml configuration and receipt before identity publication or selection. Dynamic role fallback refuses in background mode until a selected runtime decision can be persisted. This check does not snapshot referenced runtime/agent/MCP files or prevent later concurrent configuration edits. The launcher writes the session (state `queued`), an owner-only launch file and the queue entry, then starts a detached worker that records its pid, start identity and command first, waits for its turn without a workspace lease, runs the ordinary `run_task` path with the preassigned session id, and releases its claim on ordinary owner-controlled exits; activated worker death leaves the slot quarantined; `cancel` removes a queued entry or SIGTERMs the worker's group only after its recorded identity matches the live process; `worker.log` is bounded. `queue.py` (D.1, promoted from the A.4 spike #153) is the durable FIFO session queue, bound to user, harness, session, frozen configuration and full worker identity. Queue version 3 delegates cross-store intent/selection/release to `queue_journal.py`; `queue_slots.py` fences protected reservations in shared capacity version 2. Intent precedes reservation, committed selection precedes process-local adoption, activation precedes the runner, and a durable capacity fence blocks captured tickets before claim removal and slot release. The fence retains activation history. Direct dispatch requires the full unrevoked adopted ticket; ordinary activation rechecks adoption under its file lock and after publication before returning launch authority, so failed release intent cannot resurrect retained handles or captured tickets. Ordinary capacity callers retain queue slots even after owner death. Ordinary reservations also remain counted after parent death, since their records lack descendant cleanup receipts; ordinary and queue admission both refuse automatic reclaim, and matched dead/unknown ordinary owner retries cannot activate. Recovery never launches: confirmed-dead pre-activation work reconciles; activated or ambiguous dispatch stays quarantined pending descendant cleanup evidence. Heartbeat/release/requeue match the complete owner; implicit authority stays in the claiming instance/process. Exact enqueue retries retain admitted bindings and FIFO; pending transactions cannot be rebound. Enqueue and ticket creation both require dispatch-ready scope labels to match their declared user/harness pair, preventing alternate FIFO lanes and refusing preexisting mismatches before selection. Workspace refusal restores original durable sequence regardless of callback order. Construction, `entries()` and `snapshot()` are pure reads; pending transactions are visible without repair. `queue_legacy.py` projects old records for diagnosis, archives exact private source bytes before safe migration, refuses version 1 work or version 2 claims without binding/activation evidence, and admits only empty records or fully bound ordered version 2 waiters. Nonempty capacity version 1 records refuse mutation without reservation-origin evidence; empty ones archive before upgrading. `strict_store.py` owns descriptor-bound publication and private backup validation. Full launch supervision and cleanup receipts remain D.2 requirements.

`core/failure_evidence.py` owns the versioned bounded causal schema,
best-effort causal ledger, descriptor-bound shared projection, and selected
diagnostic preview/capture/export. `core/read_model.py` exposes that projection
to CLI and dashboard consumers. Linked flow-child evidence requires matching
project and `flow_step` identity; sparse history remains unavailable. Capture
stores at most eight owner-private snapshots totaling 2 MiB for seven days and
never changes a run outcome. `acp/client.py` keeps remote JSON-RPC errors
separate from malformed transport; `acp/adapter.py` and `acp/normalize.py`
persist allowlisted causal/lifecycle metadata while excluding messages,
thoughts, tool content, stderr and protocol frames.

## `interfaces/` — entry points

`main.py` (CLI argument surface), `headless.py` (`garuda run`), `cli.py` + `tui.py`
(interactive chat), `text_fields.py` (nested record values as readable lines for
`sessions show`), `runtime_cli.py` (`garuda runtime list|inspect|handoff|recover`
plus the `run --runtime <acp>` launch path), `recovery_cli.py` (`garuda recovery
enable|disable|status|tick|cancel`, with an operator-only private-root override),
`run_guard.py` (run invariants shared
by native runs, ACP runs, and CLI handoffs: the workspace lease with heartbeat and
race, complete issuing-parent validation before delegation and borrowed
capability creation/acquisition/start/race, and the P0.17 broker approval path), `server.py` + `jobs.py` (JSON-RPC header authentication before body reads, separate bounded header/body/run capacity with excess authenticated work refused, and job queue: submit/status/
events/result/cancel), `session.py` (multi-turn state shared by CLI and SDK),
`runner.py` (assembles a run and owns workspace teardown), `onboarding.py` (C.4: `garuda doctor` — global settings validated through shared runtime loaders/parsers with errors collected across sections, config with provenance, only the harnesses roles use (fallback chains included), executable/version/login/capabilities, leases, worktrees — `garuda init` / `init --project` proposals that write only after confirmation, `config show`), `session_service.py`
(B.6: the one session lifecycle every native entry point follows — workspace,
capacity then lease, session record and baseline, approval broker, environment,
then reap, teardown, persist and release last; `garuda chat`, dashboard chats and
the SDK `Conversation` open through `open_session`, and `run_agent_task` uses the
same workspace, lease and quarantine steps around its resume recovery. Background
processes that cannot be proven dead quarantine the session: the lease stays
held with its heartbeat stopped, runtime capacity remains reserved, and the pids
are recorded. Quarantine is sticky across subsequent release/finalizer calls;
a borrowed step propagates it to its parent and retains its own reservation,
including cleanup after revocation. Ordinary reaped completion releases as
before; supervised recovery receipts remain separate work).
`ConversationRecord` in that service owns native SDK/dashboard message and
working-state checkpoints plus final outcomes. It publishes each requested turn
before queue execution, records one outer session span, and suppresses inner
turn delimiters so multi-turn recovery stays unambiguous.
The native SDK conversation owns one active turn and shares one close task
among concurrent callers. Close waits through caller cancellation until turn
cleanup and the terminal session record have settled.

`terminal_approval.py` owns `TerminalApprover`: request-aware worker, agent,
depth and waiting-count labels, plus one shielded stdin reader per event loop.
It is single-loop only: all approval users of one stdin must share that loop;
concurrent loops in different threads are not serialized. On a POSIX tty the
reader thread waits in `select()` for a complete line (or a wake-up pipe) before
calling `input()`, so withdrawal stops it without consuming input or leaving a
thread blocked in `input()` that would keep the process alive (#675). Otherwise
a withdrawn prompt retains its read ownership; that line is discarded before a
fresh read for the reprinted current prompt. Do not replace the loop while that reader is outstanding.
The locked presentation suspends all renderers through the initial prompt, drain,
re-prompt and read. Cancellation releases that suspension while the orphan input
thread can still own stdin; the next presentation drains its line.
`run_guard.approval_answerer` opts into callable `ask_request(request)` when
present and otherwise preserves string callbacks. The broker passes queue
counts on a presentation snapshot, leaving parked requests unchanged.

## `flows/` — sequential role steps (C.6a)

`branching.py` (#1054) holds `on_result` routing: the global `flows.branching`
setting (a plain read like `notify`, off and warned when invalid), the
routable results (`done` and the retryable stop codes), the main-line and
branch-step rules shared by load-time validation (`validate`, called from
`garuda_yaml.validate_flow_branches`) and `FlowRunner._run_branching`, and the
versioned `flow_branch` record (cursor, hop counts, path) with `flow show`'s
path line. The engine keeps its list-order loop for every flow without
`on_result` or a check step. `check_step.py` (#1138) runs a check step's
command (own process group, bounded output tail, group ended on timeout or
cancellation) and builds Garuda's `findings` record and the receipt's `check`
entry; the `flows.check_steps` setting is read in `branching.py`.

`notify.py` (#1048) sends flow notifications. It reads only the global
`notify` setting (a plain read, outside the configuration source capture, so
checked flows record the same sources with it off), maps each published flow
state to one event (`event_for`), claims the event's key with an exclusive
file under `<flow>/flow/notify/` and delivers on a non-daemon thread with a
bounded timeout per sink, recording the outcome (at most once, never retried).
`FlowRunner._publish` calls it for the flow session's terminal and waiting
states inside the same settled write, `engine.recover` for its quarantine, and
`ApprovalBroker._wait_outcome` for an approval parked by a session linked to a
flow step. It never raises into those callers.

`combine.py` (#1136) is the Git layer for parallel editing workers: it captures the workspace once into a detached repository
(`capture_base`), clones it per worker (`snapshot_proto.clone_detached`),
captures each worker as a tree, binary patch and changed paths
(`capture_worker`), refuses overlapping task `paths` and changes outside a
task's paths, to Git metadata files or to symlinks, chains
`worktrees.rebase_snapshot_patch` in task order to prove the patches disjoint,
and makes one `apply_snapshot_patch` that writes the working tree only and
refuses a changed workspace. Every refusal is a typed `CombineRefused`
(`combine.*` code); nothing is applied unless every input is accepted.
`restore_worker` proves a stored worker patch again against a resumed
attempt's new base; `verify_base` refuses a base repository a session changed
(`combine.base_tampered`). `delegate_edit.py` is the step itself (`delegate` with
`mode: edit`, behind `approvals.parallel_edits`): a subclass of
`delegate._Delegate` that keeps its lead turns, repair turn, progress file,
resume and capacity handling, gives the lead and every worker their own
detached repository (each session takes its own lease on it), captures and
scope-checks each worker as it settles, stops all or nothing
(`delegate.workers_failed`), checks the flow workspace and the base repository
are unchanged, proves the combination and stores the bounded `patch` output,
then records `combine: applying`, applies once and records `combine: applied`;
only the receipt follows. Copies live at `<flow>/copies/<random>/work`, never
siblings of each other or of the base and records, and are deleted on every
exit. The step's own session record holds the workspace baseline from before
any worker, so a later `patch` input carries Garuda's diff of all the merged
work. `snapshot_proto._listed` refuses an index entry that is absolute, has a
`..` or empty part, or is in the repository's own `.git`
(`snapshot.unsafe_path`), and a name that is not UTF-8
(`snapshot.unsupported_name`), before any file is read.
With `review` on the step (#1136, part 3), `FlowRunner._review_loop` runs the
step through `run_edit` as each review round's attempt: the lead gets the
findings through the round brief (`findings_block`, fenced), workers only their
tasks. `earlier_combine` lets an attempt follow an earlier one that may have
applied only when that attempt's receipt is `done` with `combine.status:
applied` and the loop's recorded changes-requested history binds this round to
exactly it (`_round_candidates`); it reads the receipts and progress files,
which `cleanup` keeps. `load_earlier` and the context digest never reuse
another review round's lead turns, tasks or patches. The review checkpoint stays
published for the step, so a plain resume after a done round goes on to the
reviewer (`_edit_review_continuation`), and is cleared when the rounds are
spent. Independence is checked against the lead and the worker
(`_reviewed_roles`) before the first session and against every member session
after each review.
With `approvals.confined_copies` (#1183) `runtime/copy_confinement.py` locks each
session to its copy, and `acp/login_refresh.py` (#1190) has the harness refresh
a login near expiry outside the lock just before each launch: it runs the command
in `login_refresh.json` (Claude Code only), once for sessions that start together,
never kills it, and never reads or writes a login. A session refused for its login
fails with `harness.login_expired` (`_EditDelegate._call`).
The same command guards the login check (#1257): `claude auth status` can start a
refresh it does not wait for, so `login_probe.probe_login` and `catalog._inspect`
call `login_refresh.before_status` first. A subscription login is read from that
command's own answer and the status command is not run; it runs only right after an
answer without one. A refresh that is unfinished, failed or unproved (Claude Code
older than 2.1.330) reads `cannot_tell`, never logged out. In a flow the owner
checks such logins before the owned fallback probe (`fallback_probe._owner_logins`),
because that probe kills everything it started.

`orchestrate.py` (#1234, first part #1235) owns the `orchestrate` step: the
user-level `flows.orchestrate` switch (`parse_settings`, `enabled`; fail closed),
the role rule (no `web: true` on a native or read-only one: `configured_role_problem`
at load, `plan_problem` and `session_plans` before launch,
`flow.orchestrate_role_unsupported`) and `run_refusal`, the one question every
engine gate asks (`FlowRunner._orchestrate_gate`, also first in
`_parallel_edits_gate`, `_owned_delegate_gate` and `_confined_copies_gate`):
queued, quota-recovered and other owned runs, and owned runs with
`approvals.confined_copies` or a member that is read-only on an external harness
without a confinement image (`owned_member`, #1253), refuse the step
(`flow.orchestrate_unsupported`), and so does a run with the switch off
(`flow.orchestrate_disabled`). A branching flow without a check step and quota
auto-recovery refuse it too. The parser is `garuda_yaml._orchestrate_step`.

The loop (#1236) is `orchestrate.run` and `_Orchestration`; it does not
subclass `delegate._Delegate` but reuses its helpers (`validate_tasks` with an
orchestrate `TaskSchema`, the notes repair turn, the progress file and
`attempt_proof` quarantine) and `combine`'s copies. `capture_base0` takes Base_0
of the Git workspace and makes the rolling integration copy I. Each lead turn
(`lead_turn`, labels `lead-N` and `lead-N-retry`, one fresh retry with a
`[garuda]` note) runs in a throwaway copy of I with the lead role's permissions
and `prompting.assemble_orchestrator` (agents table, the condensed rules, plan,
task ledger, the latest round's notes in full, older notes cut, the round's
diff; about 40,000 characters, older notes dropped first, then the diff).
`parse_lead` checks the `tasks` (ids `r<round>-<id>`, a known agent, disjoint
edit `paths`, `inputs` naming earlier done tasks, the round's `task_room` under
the run-time session cap) or `summary` block. `run_round` runs the round's tasks
at once, at most `min(max_parallel, harnesses.<id>.max_parallel)` per runtime,
each in its own copy of I with its agent's role, `approvals.allow` and, with
`web: true`, the `fetch` tool kind (`prompting.assemble_agent`); `run_task`
verifies the base, captures the change and fails a task that changed a file
outside its `paths` or gave no notes after the repair turn. Accepted patches are
proved and applied to I (`_integrate`). On the summary, `finish`
captures I against Base_0, checks it against the union of accepted paths and
applies it to the workspace (refused as `combine.stale_base` if the workspace
moved). When the last, summary-only turn gives no usable reply after its retry
and some work was accepted, `_garuda_summary` stores Garuda's own summary (the
task table) and the receipt's `warning` (`flow.orchestrate_lead_no_summary`), and
the work is applied as usual. Two rounds in a row where every task failed stop as
`flow.orchestrate_stalled`; a Claude usage limit pauses the step
(`flow.quota_wait`), another runtime's limit fails that task. `cleanup` removes
every copy on every exit path. `summary_lines` prints the summary in
`garuda flow run`.

Records and resume (#1237) use the same append-only progress file: `_record_lead`
before a decision's tasks start, `_run_recorded` as each task settles (its patch
stored first by `_keep_patch`, under
`<flow>/orchestrate/<step>-<attempt>/round-N/`), `_record_round` after the combine.
`load_earlier` picks the attempt to reuse (same `context_digest`, not withdrawn; an
attempt that stopped while still replaying is passed over for the one it replayed);
`run` then takes each turn from `_reuse_lead` and `_reuse_tasks` until the first one
that does not hold, writes `resumed` (`_go_live`) and runs the rest. `_restore`
proves a stored patch again, and a replayed round goes through `_integrate` like a
live one. `_cap_stop` holds the session cap (reused sessions count, lost ones do
not) and the total over all attempts (`flow.orchestrate_sessions_spent`).
`recovered_fields` gives an interrupted attempt's receipt its rounds; `table_lines`
is the `garuda flow show` table and `read_model._orchestrate_attempt` the
`orchestrate` block of `flow show --json` and `flow export`.

`orchestrate_native.py` (#1238) holds what a native-loop lead or agent needs beside
an ACP one: a deadline on every session (`limits`; `start` cancels a session that
outlives it and turns a configuration refusal into a failed result,
`flow.orchestrate_session_refused`), the lead's `submit_tasks` and `submit_summary`
tools (`LeadReply`, checked by the same `parse_lead`; the first accepted one is final and
ends the session through `ToolResult.ends_turn`, #1261), notes built from the
`task_complete` summary and the measured files (`built_notes`), and removal of cache
directories before a copy is captured (`drop_caches`, for every agent since #1250; a file
the workspace's index tracks still counts). `StepLaunch.copy_of` names the
flow workspace a session's copy was made from. Only `_Orchestration.session` sets it.
`agents/setup.py` uses it to keep the project's own agent definitions project content
in the copy, and `mcp/trust.py` to check a server in the copy against the workspace's
grant; nothing is ever granted for a copy. In an owned run (#1247) the session runs in its
worker (`role_worker._native_in_copy`): the request carries `copy_of` and the lead's tools as
plain values (`LeadReply.record`, with the turn's `orchestrate.ReplyRules`), the worker
rebuilds them and holds the same deadline, and its result's `native` record says how the
session ended and whether its text is an accepted or refused submission. The parent parses
the reply again with the same `ReplyRules`.

`orchestrate_review.py` (#1240) is the step's side of `review: {by}`. The engine's
`_review_loop` runs `orchestrate.run` once per review round, under the rules of a
reviewed edit delegate: `begin_session` records the workspace baseline before the
intent (the receipt's `session_id`), the lead gets the findings
(`findings_block`), and `earlier_combine` lets an attempt follow applied work only
as the next round of exactly the reviewed attempt. Records are reused only within a
review round, and each round has its own session total. `_reviewed_roles` and
`review.reviewed_role` name the lead and every agent; `_independence` reads every
member session. A check step flow runs the step from `_run_branching`;
`branching._orchestrate_once` proves at load that no route leads back to it.

`orchestrate_owned.py` (#1242) runs the step in checked CLI flows and dashboard flows.
`OwnedSessions`, a base of `_Orchestration`, launches every session through
`_Delegate._owned_launch` (its own capability on the flow's lease, `delegate_session`)
and proves its closure before anything reads its reply or copy; an unproved one stops
the heartbeat and quarantines the flow. `settle_interruption` settles a stop as
`flow.interrupted` until the attempt records `combine: applying`. The receipt gets
`closures`, each done task's `patch` digest and one `evidence_boundary` taken after the
apply; `_evidence_coverage` checks them with `check_receipt` and `check_patches`. A
reviewed attempt must also name its own `orchestrate-combine` session record and its
review round there; an unreviewed one may name neither.
`gate_history` reuses only turns and tasks whose sessions an earlier receipt proves
closed. After the flow's process was killed, `crash_sessions` gives `crash.prove` every
session the attempt launched, and `crash_fields` gives `_settle_crashed` the receipt's
rounds and closures (refused when `applying` was recorded or the workspace changed).
`scenarios/authority._orchestrate_scope` is the dashboard's admission.

The dashboard's task table (#1243) is `interfaces/web/orchestrate.py`: `add_view`
adds `flow.orchestrate` to `GET /api/sessions/<id>` from the same progress records
(`delegate.read_progress`, `orchestrate._turns`), the receipt and the stored notes,
plan and summary, every text and list bounded. `static/views_orchestrate.js` draws it
and patches the page in place (`morphInto`), so opened notes, scroll and focus stay.

The flow picture (#1270) is `interfaces/web/flow_picture.py`: `picture` answers
`GET /api/sessions/<id>/picture` from the read model's flow view, launch records, step
sessions and the usage ledger (`_Sessions` finds the role of a usage record's session).
`flows/plan_record.py` writes the plan it draws for later steps (`flow_plan`).
`static/flow_picture.js` draws it (`flowline`, `wing`, `wingUpdate`) and
`static/views_flow.js` is the tab around it on the run page. The browser check is
`tests/browser/check_flow_picture.py`; its `seed` also feeds `tests/test_web_flow_picture.py`.

Activity and the run page (#1273): `interfaces/web/activity.py` answers `GET /api/activity`
(one status word per run, filters, old runs without an outcome folded and counted) and
`static/views_activity.js` lists it; `static/views_run.js` is the one page of a run, over
`GET /api/sessions/<id>` and `/api/runs/<id>`. Browser checks: `tests/browser/check_activity.py`
and `check_run.py`.

Read-only roles (#1239, `orchestrate.read_only`) may lead and take `paths: []` tasks.
`session_plans` asks the engine's `_check_confinement_image` for each harness one, so a
role with neither an image nor the separated tier stops with
`workspace.readonly_unenforced` before anything launches. A session gets
`StepLaunch.separated` where `FlowRunner._separated` says so (its member records
`readonly_tier: separated`), and a native one `no_edits`, the `readonly` ceiling.
`check_read_only` refuses a `tasks` block that gives such an agent `paths`; the
workspace guard in `_attempt` runs whether or not there is anything to apply. The tier is
part of `context_digest`, so a resume never reuses a session under another tier's name.

In an owned run (#1253) a read-only harness role must have an image
(`owned_member_problem`). `needs_container` marks its sessions, and `_closed_step` with
`contained` then requires the same proof as a read-only step's: both of the session's
containers absent (`engine.containers_absent`). `check_receipt`, `proved_sessions` and
`crash_fields` ask it again of the recorded closures. `DockerRoleOwner.require_image`
refuses before anything is created when Docker or the image is missing, and
`owned_role` then reports the session as never started. A stop while the container is
prepared settles only when Docker had answered every create (`creations_answered`).

`signoff.py` (#1053) owns sign-off steps: write-once request, decision and
"note returned" records under `<flow>/flow/signoffs/`, each named by step and
the sha256 of the artifact shown, so the engine's gate
(`FlowRunner._signoff_gate`) reads only the answer for the producer's current
artifact. `answer` (behind `garuda flow signoff`) refuses a stale digest, an
expired wait, a second answer or a bad note, redacts the note and never writes
`meta.json`. Nothing here is a receipt or a journal entry, so checked-flow
evidence and resume checkpoints are unchanged; `flow.signoff_wait` is in
`RESUMABLE_CHECKED_STOPS` and `notify.WAITING_STOPS`.

`publish.py` (#1139) owns `garuda flow publish` and `garuda flow follow`. It
reads only the global `publish` and `follow` settings (a plain read, like
`notify`). `approved_candidate` re-derives the tree it may push from a flow id
(completed, a valid `review_approved` record whose workspace version is the
worktree's fingerprint now, passed checks for a checked flow); `_push` is its
only caller that pushes. Records live under `<flow>/publish/`, never in the
journal or receipts. A round is an ordinary new flow run through
`FlowExecutionService.run(..., follow=...)` in the origin's worktree; the
runner publishes `flow_follow` into its meta and `_review_loop` gives its
reviewed step's first attempt the fenced `prompting.FollowFeedback`. The CLI
handlers are in `interfaces/publish_cli.py`; `gh` is run as argv, never through
a shell.

`quota_recovery.py` owns private versioned continuation records for quota-stopped
sequential CLI flows. This flow orchestration service may use the ACP quota
reader; the generic runtime contract stays independent of ACP transports.
Operator enablement authorizes enrollment. Admission captures configuration and
source facts; continuation validates settled receipts and a workspace checkpoint
under the flow lease, preserves review-loop progress, and dispatches through
`FlowExecutionService.resume`. Fresh same-account Codex quota must clear every
reported window after step preparation and immediately before ACP prompt
delivery. Durable claims prevent cron/manual races; a typed `RecoveryWaiting`
transition retains the pending step when availability disappears. Missing quota
evidence remains waiting, changed authority/workspace/receipts block, and a lost
owner becomes `uncertain` without replay. The shared session Stop path revokes
the same pending record as recovery controls. `default_root()` honors the
operator's `GARUDA_RECOVERY_ROOT`; a CLI `--root` overrides only that command.

`checked_quota.py` lets a checked CLI flow wait out a Claude usage limit in its own
process: only a settled `flow.quota_wait` stop (resume checkpoint, closed owned worker,
evidence boundary, typed limit with a future reset) qualifies; the wait records
`flow_quota_wait` with its owner, sleeps until the reset plus quota recovery's margin and
continues through the checked resume path. `FlowExecutionService.run`/`resume` take
`wait_for_quota` (the CLI passes it); a live waiter makes `resume` refuse.

`infra_wait.py` (#1051, a flow's `infra_wait: true`) classifies a failed step's recorded
cause as an infrastructure failure (`transient_cause`: `AcpExitError`, or `AcpRemoteError`
whose detail matches `long_step.transient_text`) and plans the bounded wait from the
step's trailing `flow.infra_wait` receipts (`plan`: backoff, cap, `capped`). The engine
(`FlowRunner._infra_stop`) raises `flow.infra_wait` for a plain or review step, a group
whose failed members all failed so, and a delegate lead, citer or wholly failed round;
such attempts do not count against `retries` (`_infra_waits`). `pending`/`wait` mirror
`checked_quota` for checked and unchecked CLI flows (record `flow_infra_wait`), and
`FlowExecutionService._quota_waits` waits on either stop.

`service.py::FlowExecutionService` is the shared in-process run/resume facade.
It resolves effective packaged/configured flows, refuses unknown flows and
missing roles before engine admission, and returns the engine outcome together
with recorded review/state evidence. `interfaces/main.py` keeps CLI rendering
and exit handling; `flow show` keeps its read-only receipt projection.
`run_prepared` accepts an already compiled starter plan, exact captured source
facts, admitted role/runtime values and a durable operation binding. It rechecks
those values under the flow lease before the first child and uses the same engine,
approval broker, owned role execution and publication policies as CLI flows. The
facade accepts a bounded `checks` tuple from `flow run --check`, freezes effective
check authority with exact parsed source identities before admission, and
refuses unsupported hosts before step launch. The engine revalidates sources
under its parent lease and solely owns finalization. `verification_records.py`
also stores the original CLI check selection privately. On a supported stop
before phase intent, the engine verifies that selection, the stopped candidate,
and the original `flow_evidence.py` baseline and attempt boundaries under a new
lease. Once verification has started, the facade only reconciles phase records.

`engine.py` runs a `garuda.yaml` flow in one workspace: the parent flow session
is created exclusively after the engine takes its workspace lease (a busy
workspace creates no parent, and a reused ID cannot overwrite one). It holds
that lease from the first step to the last and lends each step
a revocable `LeaseCapability` (`interfaces/run_guard.py`), so nothing outside
the flow takes the workspace between steps and no step keeps it. Per step
attempt it resolves typed inputs, journals the intent (fsynced) before launch,
runs the step as its own session, applies the no-edits guardrail, takes
declared outputs only from the structured-output envelope, and writes an
immutable receipt. An intent without a receipt is quarantined by `recover`,
never replayed; `resume` continues past receipted steps only, and past a reviewed step only after its recorded `review_approved` (else `flow.review_unresolved`). An ACP step's artifacts come from its full in-memory reply, not the bounded stored summary. `artifacts.py`
stores bounded artifacts once (owner-only, no symlinks) and refuses forged,
escaping, symlinked or stale inputs. `review.py` (C.7) parses the bounded review block whose `FORMAT` every reviewer prompt states (`verdict:` plus `- [severity]` findings, an empty `findings:` for none; under an approval a common "no findings" line such as `- none.` also reads as none (#761); invalid output stops the flow, resumable on a checked flow by rerunning the reviewer, a blocker or major finding requests changes; an optional `requirements:` ledger of `- R<n> met|unmet|unverified:` lines), applies the derived-severity `gate` (`review.gate: strict` by default: an unmet requirement, or a minor/nit finding citing one or stating that a check fails or a requirement is not met, becomes a major finding naming what blocked it and `changes`; `unverified` does not block; `labels` trusts the labels), drives the retry loop — only the reviewed step reruns with the findings, `max_rounds: N` meaning at most N+1 pairs — and enforces independence: the reviewer's actual runtime and model may not match the reviewed role's, its fallbacks' or its consults'. Results read `review_approved` / `review_changes_requested`, never verification. A reviewer may instead return a strict version 2 JSON review (severity, workspace-relative path and line range, message, evidence, verification, optional uncalibrated confidence); invalid structured output stops the flow like an invalid line review. `build_packet` freezes each round's review packet from the reviewed step's receipt and session records (candidate workspace version, recorded changed files or `unknown`, reviewer role/plan/no-edits, digest); the engine refuses `flow.review_stale_candidate` when the workspace differs from that candidate before or after the review, reports a change list cut by session meta as incomplete (or unknown without a recorded `delta_changed_total`), and, when the candidate version is unknown or outside a git work tree, marks the binding unenforced and refuses an independent review with `flow.review_candidate_unknown` (#362). `review_evidence.py` (#421) adds the real loader outcome for each changed `garuda.yaml` or `.agent/agents/` / `.garuda/agents/` definition (bounded: loaded with config digest, project-supplied keys and withheld untrusted values, or the loader refusal; `not-loaded` for a nested `garuda.yaml`, `shadowed` with the winning path for an outranked definition), parsing only; its `complete` follows the change list's own completeness, so a cut or unknown change list never yields a complete config block. A `parallel` group (C.8b) runs every member at once on one detached A.5 snapshot repository, never the workspace: native members run `readonly`, external ones must be `readonly` roles whose Docker confinement is preflighted before any member launches, and the source and snapshot must both be unchanged afterwards. `packaged.py` (C.6b) ships eleven flows, each described in its docstring (for example `pair`, `plan-build-review`, `research`, `team-build` and `orchestrate`; scout, planner, reviewer and lead steps are `no-edits` outside delegate and orchestrate steps), lets a same-name configured flow replace one, and lists the roles a flow needs when some are missing. `launch.py` starts native steps through
`run_agent_task` and ACP steps through `run_acp_task`, each borrowing the flow's
lease. The engine's quota-recovery hooks capture settled review checkpoints,
classify only proved Codex quota stops after child closure, and validate the
admitted source, configuration, workspace, and receipt evidence before each
resumed step. Completed receipts and review rounds remain authoritative; no
transcript or completed action is replayed. With recovery enabled, the engine
projects explicit `unsupported` state for owned flows; the service does the
same for check-protected flows and for flows with a parallel, delegate, orchestrate,
sign-off, check or branching step or `retries`.

### Step helpers

What the engine and the step kinds share. Each file's docstring has the detail.

| File | Owns |
|---|---|
| `delegate.py` | The `delegate` step: a lead plans, workers research in parallel in empty scratch folders, an optional citer adds citations. `delegate_edit.py` and `orchestrate.py` reuse its helpers and progress file. |
| `owned_group.py` | A parallel group in a checked or dashboard flow (`approvals.owned_shapes`): each member is its own owned worker. |
| `prompting.py`, `memory.py` | The prompt of every flow session, and the bounded briefs of earlier attempts and rounds, built from Garuda's records with agent text fenced as data. |
| `requirements.py` | The combined requirements table of a parallel review group. |
| `long_step.py` | The policy for a step of many turns, and the one repair turn for missing output blocks. The hook it uses is `runtime/turn_hook.py`. |
| `launches.py`, `live_status.py` | Which session a launched attempt runs as, and its tool and approval state while it runs, for read-only readers. |
| `measure.py` | A receipt's `measure`: prompt size, sessions, turns, tool calls, time and reported usage. |
| `checkpoints.py` | Commits of a worktree flow's files on private refs after every attempt; `garuda flow rollback` restores one. |
| `crash.py` | Settles a checked flow's attempt after its parent was killed, only when its whole process tree is proved gone. |
| `protections.py` | The user-level `flows.protections` switch, recorded per flow. |
| `patch_change.py`, `stray_changes.py` | Whether a `patch` step really changed the workspace, and the refusal to resume over a read-only step's leftover change. |

## `triggers/` — flows that start by themselves

`settings.py` parses the `triggers:` block of the global `settings.yaml` (a plain
read, like `notify`), whole or not at all, and refuses a project's block.
`store.py` keeps one document per trigger, replaced atomically under that trigger's
`strict_store` lock: the claimed events, the source's cursor, the failure count and
the notices to send change in one write. `dispatch.py` is the shared part: claim an
event once, overlap, daily limit, start, settle, pause. `tick.py` is the minute
look (`timer.py` installs it); `runner.py` is the process a flow runs in, through
`garuda flow run`'s own parser and `run_flow`. `view.py` is what the CLI and
`garuda doctor` show. `event_text.py` redacts, cuts and fences the text of an event, and
`notices.py` tells a person about a run that could not start, an uncertain one or a paused
trigger, through the `notify` sinks. The commands are in `interfaces/triggers_cli.py`.

An event moves one way: `queued` (claimed; nothing launched) → `starting` (written
with a new token before a process is launched) → `running` (that process took it
over under the lock, with its pid and start identity) → an end. Only `take` lets a
flow begin, and it succeeds once. So `starting` proves that no flow ran and may be
closed as `start_failed`; a dead owner of a `running` event is settled from the
flow's own session, else `uncertain`. No step moves an event back.

### Adding a source

A source is one file, `garuda/triggers/sources/<name>.py`, that exports `SOURCE`. It
is found by its file name (`on: {<name>: ...}`), so no shared file lists it. It
finds events and never starts, limits or records anything.

| `Source` method | Must |
|---|---|
| `parse(raw)` | Validate `on.<name>`; raise `ValueError` for anything unclear |
| `describe(spec)` | Say it in one line for `garuda triggers list` |
| `baseline(spec, now)` | Optional. The state to start from when the trigger is new, its `on` changed, or it comes back from a pause. `None`: the first `poll` takes it and returns no events |
| `poll(spec, state, now)` | Optional. Return `Poll(events, state, note)`. Called without a lock; must bound its own time to 30 seconds. An exception keeps the old state |
| `next_run(spec, state, now)` | Optional. When the next event is due |
| `workspace(spec, event, workspace)` | Optional. The folder the flow runs in, asked in the flow's process just before it starts. An exception is a run that could not start |
| `docker_only(spec, event)` | Optional, default false. True: `garuda flow run` refuses the flow (`flow.docker_required`) unless every step and check of it runs in Docker, now and on a resume |
| `add_commands(subparsers)` | Optional. More `garuda triggers` subcommands; each sets `source_command`, a function of the parsed arguments that returns the exit code |

An `Event` has a stable `key` (the same thing always gives the same one), a
`summary` of identifiers, optional `data` (text from outside: the shared code
redacts it, cuts it to 16,000 characters and fences it after the user's task),
`facts` (small JSON values that `workspace` needs back; never shown to an agent) and
`refused` (`(code, reason)`: recorded in the history, never started).

A listener that is told of events calls `dispatch.accept(store, trigger, event)`,
which returns once the event is on disk and says whether it was new, then
`dispatch.start_next(store, trigger)`; the next tick starts it if the listener dies
in between. It must read the settings again for every event (`settings.load()`): after
an edit of `on`, waiting events of the old one are skipped as `changed`. Ids of the last 4,096 started and 4,096 other events are remembered
after they leave the history.

### The GitHub source

`sources/github.py` reads pages of pull requests or issues, newest first, from GitHub's
GraphQL API with `gh api graphql` (an argument list, fixed host). Its state is a position
in GitHub's own time, plus the last commit of each open pull request for `updated`. What
does not fit in one poll is read by the next ones from a saved page cursor, and the
position moves only when a look is complete. `workspace/pull_requests.py` fetches an
event's commit by its id and adds a detached worktree with hooks and filters off; its
docstring has the cleanup rule. `flows/docker_only.py` is the check behind
`docker_only`: `FlowExecutionService` calls it on the very configuration the flow then
runs with, and the session's `trigger.docker_only` makes a resume call it again. A linked
worktree reads the main checkout's `garuda.yaml`, so a pull request cannot change its flow.

### Webhooks

`sources/webhook.py` holds the settings (`when`), the exact match and the two
commands. `listener.py` is the HTTP side of `garuda triggers serve`: a local address
only, one request per connection, time limits for the whole head and the whole body,
and when too many connections are being read the oldest is dropped. `webhooks.py`
decides what a request means, without sockets: the secrets file, the proof (before
anything is parsed, with the same work and answer for a name that does not exist),
the allowances, the event's key, then `dispatch.accept`. The answer goes out after
that; `start_next` runs in a thread of its own. All secrets are in one owner-only file,
`<root>/webhook/secrets.json`. The first time of a body without a delivery id is
written to `triggers/<name>/webhook.json` before the event, so the ten-minute rule
gives the same key after a crash.

## `scenarios/` — packaged starters, compilation and owned flow admission

`catalog.py` loads strict version-1 definitions, briefs and example inputs from
installed package resources, independently of `garuda.yaml`; it never loads a
project catalog. `compile.py::compile_scenario` produces a serializable
`types.py::LaunchPlan`: labelled task, effective flow/role bindings, original
redacted structured inputs, source/configuration digests, explicit supported
options and the shell-quoted equivalent existing command. Role agent definitions
bind through `agents/role_agent.py`'s pure resolver; their source digests are part
of the preview identity. It grants no
authority and starts nothing. The CLI exposes this compiler through
`interfaces/scenario_cli.py` and the read-only dashboard transport
`interfaces/web/scenarios.py`.

`examples.py::materialize_reconnect` copies installed resources into an
exclusively new selected directory outside existing repositories and initializes
local Git without inherited repository-directed environment/global hooks/config.
The canonical ordinary source lives under `examples/workflows/reconnect/`,
narrowly packaged as namespace resources; no second template source is maintained.
Its six deterministic checks preserve retry behavior, not the requested future
status feature. The example needs pytest but no Garuda model or agent at runtime.

`handoff.py` provides one read-only plan selection path for both feedback and
`build-review`'s `pair` variant. `FLOW:STEP:ATTEMPT` must identify a completed
same-project sequential producer with matching receipt, intent/receipt journal
ordering, child-session lineage and exactly one plan artifact. `artifacts.load`
remains the content validation owner; its descriptor reads check regular-file
identity after opening and do not follow parent symlinks. Plans are delivered in
full after redaction/escaping, alongside all recorded approved task fields.
Recorded input/task/scope hashes detect inconsistent changes; private store
records are local evidence, not cryptographic proof against a writer who can
rewrite the whole store. Legacy plans require explicit constraints. The final
compiled task budget applies after labels, escaped content and inherited scope;
required content is refused rather than clipped. Preview writes no source or
context files and never launches implementation. `pipeline.py` projects a flow's steps for the preview and the Flows page, as a pure
read. `digests.py` owns canonical
starter hashing shared by compilation and recorded-input validation.

`service.py::StarterService` adds a pure library, preview and explicit Build and
check compilation. Listing needs no invented task inputs; preview and readiness
share the same resolved configuration/role plans via `compile_with_context`.
`launch_intents.py` owns one private, owner-bound operation record under the
session store: canonical digest identity, serialized cross-process prepare and
legal fsynced transitions. `authority.py` derives the descriptive server envelope
from the selected workspace, operator ceiling, exact role/runtime scope and
available lifecycle capabilities; `start_authority` selects `flow_authority` or
`run_authority`, which share the per-role fallback, ceiling and read-only ACP
blockers and add the run-option blockers. `gateway.py` is the only browser starter
dispatcher. Flow plans enter `FlowExecutionService.run_prepared`; run plans enter
`agents/role_runs.py::RoleRunService.run_prepared`, which executes one owned parent
with exactly one plain role step and the exact previewed task. Either way:
it reserves an intent, recompiles, verifies both digests, schedules one task on
the server loop, projects the authoritative session and drains it at shutdown.
Foreground projection requires the matching intent to publish terminal before a
terminal parent becomes terminal in public status; stale admitted reads remain
nonterminal and status reads never advance or replay the operation. Existing or
restarted operations are read/reconciled without replay.
`interfaces/web/scenarios.py` serves the installed library/detail, pure POST
preview, shared selected results, POST start and operation status behind existing
dashboard authorization.
It accepts allowlisted workspace indices and strict unique-key field JSON;
request definitions and cross-project grants are refused. Read-only contexts
retain the same workspace list without creating `LiveRuns`.
`DashboardContext.allowed_workspaces` uses the live owner's list when attached,
including an empty list, for both configuration and preview enforcement.
The plain-script
`static/views_scenarios.js` owns Starters forms, preview/copy, stale-response
invalidation, retained operation IDs and polling, and the result panel reused by
the run page. A Linux write-mode preview may expose **Start flow**,
**Start run** or **Ask role** when its current readiness and server authority
allow it. Read-only, unsupported-host and unsupported-option views remain
copy-only. An implementable
plan opens an explicit follow-up form.
The static Setup projection is `core/setup_view.py::configuration`; full
`setup()` also performs discovery probes and is not used here. Readiness calls
`flows/review.py::check_independent` directly and honors the effective flow's
review policy: required collisions need setup; explicit user-authored waivers
are labelled **review not independent**; an override without review says
**no review**. Primary, fallback and configured consult aliases use the trusted
registry retained by role resolution, without discovery. Unknown or disabled
references cannot prove required independence. `RolePlan.identity_registry` is
transient evidence, excluded from record/repr/equality, preserved through
fallback selection and agent binding. Required review refuses unknown identities;
waived review retains its policy and labels unresolved configured evidence
unknown while preserving actual launched/consulted records.

Readiness is configured preflight, not proof of future execution. Actual runtime
version/options/login remain unprobed and cached login conclusions are historical;
unknown resolution or unproven options say `not-checked`. Missing roles, disabled
runtimes and unavailable executables need setup before admission. Read-only ACP
roles need a configured Docker confinement image and executable; static readiness
never claims that the runtime mount/permission preflight has passed. Role model IDs
compare exactly under the existing rule; missing IDs show **harness default**.
Single-harness collisions offer, in order, a second harness plus `garuda init`,
Build and check through `run-with-role` with **no review**, or a flow-copy command
for an explicit user-authored waiver. No remedy creates a waiver or starts work.
Build and check preserves the supplied goal, requirements, exclusions, constraints
and sources, and accepts explicitly selected checks; actual acceptance remains
owned by the existing role run. `build-review` selects authorized configured
checks automatically and finalizes them on Linux under the flow owner. Missing
checks report verification `unavailable`; unsupported supervisors refuse checked
flow admission with that diagnostic. Planning
starters never select checks automatically. Questions recommend an idle live
checkout because another writer can cause no-edits output withholding.

`inputs.py` owns typed fields/options and delivery limits (32,768 characters per
text field; 128,000 characters/512,000 UTF-8 bytes for the final escaped task).
Required input is refused rather than clipped. `sources.py` handles at most
16 references: file paths/sections contained in the workspace, hashed through
regular-file descriptor reads (16 MiB maximum per file), and session refs.
Session refs use `context/tags.py::resolve(read_only=True)` under the existing
cross-project user grant and `brief.py`'s redaction/shared budget. The read-only
tag path uses `core/project_identity.py::existing_project_id`: existing key
only, no lock/allocation/repair or filesystem-identity Git probe. Brief checks
are not claimed current in preview. Full plan-artifact handoff is separate;
the `pair` variant requires its validated explicit same-project producer reference.


### Starter execution and results (#308)

`scenarios/service.py::StarterService.start` recompiles approved inputs against
current sources/configuration and checks readiness before dispatch. It records
`LaunchPlan.launch_metadata()` through the existing session/flow owner.
`agents/requests.py` translates the compiler's quoted equivalent command into
existing parser arguments, never a shell invocation. Foreground role setup has
one owner in `interfaces/role_execution.py`; `main.run_task` delegates to it.
Background serialization preserves starter metadata and the actual admitted
session ID/store, and the worker revalidates the frozen request after waiting
for capacity, before runtime dispatch. ACP worktrees use `session_service.choose_workspace` and its
cleanup contract; flow child launches use their parent's selected store.
`agents/role_runs.py` is the dashboard's run-kind owner instead of that CLI path:
`role_run_flow` builds the single internal step (`run`, or `ask` with
`write_policy: no-edits`), and `RoleRunService.run_prepared` passes it to the
shared owned parent path with `launch_kind="run"`, so the engine hands the child
the exact task and names the parent from the `name` option.
`agents/run_workspace.py` settles workspace selection through cancellation and
discards only newly created trees whose parent never entered execution admission
(including a queued parent reserved before workspace selection).
Run parents bind source authority separately from worktree execution identity;
children receive the existing worktree metadata and its parent cleanup owner.
`WorkspaceLeaseGuard.snapshot_lifetime` supports issued read-only role parents
without loosening the mutating-only acceptance snapshot contract.
`workspace/owned_confinement.py` owns exact Docker container lifetimes for
read-only/no-edits ACP children: supervised CLI operations, nonce-labelled
preflight and runtime containers, private `owned-docker/<child>/intent.json`
before creation, exact IDs before container start, and `closure.json` only after
verified absence and resource-record agreement. The child
attaches to the parent's already-created container using its pinned Docker
executable. Foreign identities, API ambiguity and publication failures retain
the same workspace/capacity quarantine.
`agents/fallback_probe.py` owns bounded pre-prompt discovery for admitted
fallback chains. The compiler captures all candidate profiles and authority;
the engine publishes probe intent/closure and selected identity in the parent.
The child consumes the discovered executable/version without probing again.
Owned role preparation also retains admitted source facts to reject configuration
drift during probing or preparation.

`core/read_model.py::starter_result` delegates selected evidence projection to
`core/starter_read_model.py`, with selected record validation in
`core/starter_evidence.py`. The shared flow view accepts already validated
receipts, preserving its attempt/edge projection. `core/session_records.py`
provides bounded, no-follow metadata/journal reads shared with handoff validation.
The result includes existing inline acceptance receipts and separates
process/work/outcome, review/policy and acceptance evidence,
reports partial coverage, and validates full historical artifacts through the
existing artifact loader. It never probes Git, liveness, a model or network;
active-owner state is disclosed as unprobed. Stored summaries may be clipped and
withheld output stays withheld. The handoff owner validates an offered explicit
implement-plan command; reading results starts nothing. Effective review policy
is recorded at flow begin so an explicit waiver remains visible even before a
reviewer runs.


## `eval/` — measurement, outside the agent

`harbor_adapter.py` (Harbor benchmark integration; pins `mode="eval"`),
`harbor_environment.py`, `answer_checks.py` (decidable deliverable checks
derived from the task statement, such as a named result file existing and
parsing), `ablation.py` (per-variant config matrix; `run_minimal_pair` replays
one ScriptModel script with one selected boolean mechanism changed),
`atif_export.py`, `dashboard.py`, `costs.py` (four-tier cost resolution),
`pricing.py` (the versioned price snapshot `costs.py` resolves against, so a
reported cost does not move when an upstream table does).
`contract_matrix.py` (P1.10: every adapter against the common scenarios from
declared capabilities — scenario coverage derives from manifest/runtime
capabilities plus harness behaviors, vendor rows run stand-ins and are
labeled simulated, support needs zero failures plus a PASS; per-adapter JSON
reports; the shared lifecycle itself lives in `garuda/runtime/conformance.py`).
`live_harness.py` (P1.11: opt-in single-prompt smoke runs against installed
harnesses with exact reporting, fixture workspaces, fake-agent script path
so linked checkouts work; the report names the answering model and the
handshake-reported adapter version; CI never sets the gate variable).
`harness_matrix.py` (P1.12: model × harness comparison fed by real eval runs,
unknown costs/completions kept unknown, true medians, validated ingestion,
hashed prompts, per-cell trial counts, and handoff rates).
`dual_model.py` (P1 #81: paired model schema and release gates; committed
fixtures are synthetic contract examples, never evidence that a live release
gate has passed. `paired_result_from_agent_result` and `save_paired_results`
turn native event trails into reproducible, metadata-bound paired-trial reports;
only collected paired trajectories may support a rollout claim).
`paired_report.py` (the read-only `garuda eval dual-model report` service:
loads terminal native sessions only, requires the pinned task mix and
provenance, emits aggregate trial records without raw events, and refuses
incomplete pairs or an accidental report overwrite. Its input validation and
session-to-record projection deliberately share this one trust
boundary, rather than allowing a second entry point to bypass the refusals).

`minimal.py` loads the frozen, digest-identified `fixtures/minimal-v1.json`;
schema drift requires a reviewed evaluation revision rather than inheriting new
`AgentConfig` defaults. `incidents.py` drives synthetic fixture repositories
through the existing native loop, Environment, config, permission, no-edits,
edit, flow recovery and quota claim owners. Its opt-in contract-matrix entry
records known unguarded behavior as expected-fail. `evidence.py` validates the
additive matrix provenance: task/model/runtime/prompt/tool/environment/check,
configuration and authority identities, explicit unknowns, model completion,
authorized acceptance and contract coverage. Ordinary matrix output is unchanged.

## Everything else

| Package | Owns |
|---|---|
| `diagnostics.py` | One `Diagnostic(code, message, fix)` type and the registry of stable codes; every code has a fix template, and tests match codes, never text. |
| `consult/` | `core/advisor.py` (#385) asks an agent's declared `advisor.role` — only when it is one of the run's granted consult targets — through `ConsultService.consult` at selected `advisor.checkpoints` (default: repeated-failure only). The loop detects the first successful nonempty `todo` or `update_goal(plan=...)` for plan-ready and the first terminal submission (or tool-free completion in an ungated run) for candidate-ready. Candidate advice can defer the gate once for one ordinary turn within existing limits; the next submission still faces the same gate. `advisor.py` checks literal citations in the answer extracted from the consult envelope (`envelope.advice_body`; the model still gets the labelled envelope) against the bounded brief or a bounded, quoted shell `test -e` through the existing Environment, caps and deduplicates accepted notes, queues labelled between-turn steering, and records bounded `advisor` events. Uncited notes do not spend the note cap. Cancellation, deadline/turn exhaustion and closed runs suppress delivery; awaited consults create no detached restart path. Advice never grants, verifies or replaces review. `model/accounting.current_gate()` exposes the active run-tree gate to `ConsultService`, which passes it by reference on `ChildRequest` into the native child config; child loop and auxiliary calls use existing admission/settlement while retaining their own events and receipts. A refused model call fails the consult and is recorded as failed advice. Capped runs refuse ACP targets before capacity/snapshot/dispatch with `consult.spend_unsupported`, since external model calls cannot be metered; uncapped ACP usage stays separate and may be unknown. `service.py` (G.2) — the consult engine for native askers: authorize (grants from the user file, no nesting, ancestry), atomically reserve a durable request id bound to the payload digest (`state.py`), resolve the target role, reserve capacity without waiting, quiesce the asker, capture an independent detached snapshot repository, check isolation, run a read-only child (`garuda/consult` profile; Docker-confined ACP only), reap before release (quarantine otherwise), validate with `NoEditsGuard`, persist a text-free receipt, then release. `envelope.py` labels the answer as untrusted data; `limits.py` resolves the `consults:` bounds; `errors.py` holds the stable `consult.*` codes. `tools/consult.py` is the asker's tool (`limited_to(targets)`). For ACP askers (G.3): `transports.py` is the exact-adapter gate table (forwarding, permission provenance and quiescence, each `supported`/`declared`/`unknown`; an identity is exposed only when all three are supported **and** implemented — none today), `broker.py` the per-session `0700`-directory Unix socket bound to a rotating 256-bit token, the asker's process identity and a fixed session (a request names only target, question, brief and request id), `handshake.py::AcpConsultHost` the `mcpServers` offer and structured-identity permission auto-allow used by `acp/adapter.py` (`attach_consult`), and `interfaces/consult_mcp.py` the stdio MCP server exposing only `consult`. The token is registered with `context/redact.register_secret` before use and never reaches the child, the store, logs or exports. `agents/inspect.py::dashboard_rows` (H.11) is the Setup view's agent list (source, declared settings with provenance, definition and static prompt digests, section sizes in UTF-8 bytes/characters/estimated tokens; no text, redacted, one broken definition does not hide the rest; source-free errors/warnings through `dashboard_problem`, registry-validated codes shared with the setup fallback, detailed diagnostics kept local; registry-known unsupported fields show structural names and provenance without values, and are not activated) and `core/conversation.py::agent_info` the current session identity and recorded native execution bindings with their actual system-prompt digests. Shared `agents/setup.py` carries the compiled agent name/digest into `AgentConfig`; `core/run_state.py` snapshots a new native execution id, and `core/loop.py` attaches that binding to each actual system-message measurement, including inner runs without session-start events. Historical unbound native measurements stay unattributed; the bounded read model retains native compatibility aggregates and reads ACP request measurements from the existing ACP event trail. ACP rows label attempted request text and unknown internal system prompts. `observability/agent_binding.py` snapshots matching active runtime references and validates recorded tenure indices/identities; native runtime annotates its EventStore before the driver, and run preparation copies the annotation. ACP snapshots after identity publication/bind. Conversation rows retain known execution identities even when tenure association is unknown, with per-tenure counts and explicit unknown/omitted provenance. `agents/role_agent.py` (H.10) binds a role's `agent:` to the plan that will run: native digest in the identity, the ACP projection (effort, stricter permissions, labelled instructions; every other request refuses `agent.field_unsupported`) and `consult_spec`, a consulted native role's definition narrowed to the consult profile. Native RolePlan holds the immutable bound AgentSpec outside record/repr; shared role_agent.native_spec supplies it to CLI selection, sequential/parallel native flow activation and consult narrowing, rejecting conflicting explicit agent files before activation. Native admission also compares the agent binding’s trusted reasoning model id with the role’s exact model selector, refusing contradictions/missing aliases before activation. The shared resolver retains explicit/inherited instruction replacement intent independently of text; ACP refuses replacement even for empty/default-prefixed text, while native assembly remains unchanged. The shared consult quiescence phase maps ordinary synchronous/asynchronous errors to `consult.snapshot_unstable` before capture/dispatch, letting existing settlement refund admission and release its capacity; typed refusals, cancellation and postdispatch liveness retain their owners. ConsultService supervises asynchronous quiescence and child futures through the same deadline/reap owner, checks expiration before capture and dispatch, and retains the request/slot if callback termination is unknown. Synchronous preparation has phase checkpoints rather than interruption; reap grace is additional bounded cleanup time. Native consult receipts count structured `permission_ask.approved:false` and error `tool_result.permission_denied:true` evidence; `tools/files.py` marks caught `WorkspaceAccessDenied`, and `core/tool_runner.py` persists only that boolean and excludes those results from memo storage. Ordinary file errors never count through text matching. ACP consult receipts count persisted `approval:*` broker records with `outcome: deny`; unsuccessful child status and answer/error words do not count. `view.py` (G.4) is the read-only row model of a root task's consults (state plus receipts, status and evidence normalised, unknown kept unknown); `core/conversation.py` rolls consulted children into their asker once, keyed by ledger record, with `origin` as a grouping dimension beside `call_purpose`; `core/usage_stats.py` adds `by_origin` over original events; `core/setup_view.py` lists grants, ceilings and per-adapter transport status; `flows/engine.py::_independence` records the review decision with actual launched and consulted identities. |
| `config/` | `agent_home.py` — all `.agent/` discovery. `garuda_yaml.py` (C.1) — the strict v1 `garuda.yaml` schema (roles, harnesses, flows, checks, consult limits, sessions; safe unique-key YAML, full-path errors, v1 bounds, no `authority` key) and its layering (package < user < trusted project < CLI: whole-definition replacement, intersected ceilings, accumulated deduplicated checks, user-only harnesses/keep_days/fallbacks/consult grants, `config.conflict` for legacy keys and explicit mismatches), plus `garuda config migrate`. `project_trust.py` (C.2) — reads the project `garuda.yaml` once without following symlinks, parses the hashed bytes, and withholds its checks and native model strings unless those exact bytes are trusted in the #143 content-bound store (`garuda config trust`, interactive only). `recipes.py` — YAML multi-step workflows. `routing.py` — model aliases, bindings and ceilings, with global settings and project references parsed apart. `flow_advice.py` — advice about a valid but weak flow, shown by `garuda config check` only. `agents/setup.py::build_runtime_catalog()` is the one trusted runtime-registry builder (`prepare_runtime_catalog(workspace)` feeds it the global and project files; `acp/catalog.py::shared_registry` is a thin adapter over it): it reads global manifests and disablement, treats project refs as non-authoritative (authority attempts refuse, malformed advice warns), executes no probes (discovery runs only through `RuntimeCatalog.discover()`), and is the required CLI/SDK launch gate. |
| `flow_authoring/` | `garuda flow new` and `garuda flow skill` (#1278); the commands are in `interfaces/flow_new_cli.py`. `garuda-flows/SKILL.md` is the guide a model gets; it is not in `skills/defaults`, so it costs an ordinary run nothing; `skill.py` prints or installs it and never replaces a file that differs. `setup.py` says what the user has and what each role can touch (`powers`, from the role rules, unknown means everything). `ask.py` asks one role for text in an empty folder with no edits, no approvals and, on the native loop, no tools. `draft.py` treats the answer as untrusted: only one new flow and new roles within the user's harnesses, models and permissions, checked by the real loader and `FlowRunner.check_roles`; `merge` adds it to the file text. `preview.py` prints what the person decides on. `evals/flow-authoring/` runs drafts with the fake agent's `scripted` profile. |
| `mcp/` | `launch_files.py` statically discovers repository launch files, script directory trees, option operands and local Python modules/packages without imports, excludes bytecode caches and Git metadata, and owns project Python cache isolation; resolved Git/common directories inside the project other than its root `.git` mark code unpinned with their relative paths; `trust.py` hashes their bytes/targets and stores per-entry grants with explicit `code_pinned` status and reasons for unresolved code, package runners or code-loading environment variables. Stdio launch cwd is the workspace root. `config.py` (merge + allowlist, per-entry `required`), `client.py` (per-run server manager). Each server is held by one owner task from launch to teardown (anyio transport contexts enter and exit in that task); `start` launches all servers behind the `MCP_STARTUP_DEADLINE` barrier, stops any not ready by then so none registers tools late, admits tools in configuration order, and raises `McpStartupError` (a `ConfigError`, closing everything first) when a required server is not ready. `server_states()` is a pure read of starting/ready/failed/reconnecting/closed with redacted reason, tool count, reconnects and timestamps; `garuda mcp list` prints it and `interfaces/runner.py` records it as `mcp_servers` in session meta at start and before close. Only a stdio read stream ending by itself counts as a proved loss: the owner relaunches the admitted configuration at most `MCP_RECONNECT_ATTEMPTS` times per run (relaunches that reconnect and exit again count) with capped backoff, after re-reading its source entry (same `spec_digest`) and, for a project server, re-checking the trust grant. Admitted `McpRemoteTool` objects keep their effect and trust and call the owner's current session; schemas refresh in place, tools a server stops listing refuse, new ones wait for a new run, and calls while not ready fail without being queued. |
| `lsp/` | Optional language-service boundary (#381). `protocol.py` — `LanguageService` (definition, references, hover, document symbols, version-bound diagnostics, state that never launches) with LSP-native positions. `config.py` — `language_servers:` from the global settings file only; a project entry is reported (`agent.untrusted_project_language_server`) and ignored; relative commands, duplicate names and extension clashes are refused. `client.py` — `StdioLanguageServer`: lazy start in the local workspace root, bounded startup/request/message/document sizes, `$/cancelRequest` on timeout or cancellation, `failed` without restart on crash or protocol error (an exit is reported after a bounded wait for stderr EOF, so the crash reason is kept), refused `workspace/applyEdit`, process-group teardown. `positions.py` — file URIs and UTF-16 conversion with LSP line splitting. `edits.py` — bounded run-owned WorkspaceEdit previews, full-content SHA-256 preconditions, per-path permission checks and Environment writes with verified restoration on failure. The agent tools are `tools/language.py` (`lsp` and `lsp_apply`); `agents/setup.py::language_service_tools` adds it and `OwnedRunResources` closes it with the run. |
| `skills/` | `loader.py` — progressive disclosure, `allowed-tools` validation. |
| `sdk/` | `software_agent.py`, `conversation.py`, `flows.py` — the library surface. `flows.Flows` runs, follows, reads and resumes `garuda.yaml` flows through `FlowExecutionService` and `flows/lookup.py` (the code behind the `garuda flow` run, resume and show commands), with typed `Flow*` results and refusals. Agent runs: both with a `runtime` selector (native default, unchanged path) plus ACP single-turn runs and held multi-turn harness sessions. ACP harnesses resolve through the shared registry (unknown/disabled refused), tenures attach to persisted unified sessions with baselines, agent approvals relay to an optional handler, and `switch_runtime` runs the handoff transaction between held harnesses. Native `run(on_delta=...)` forwards the loop's live model deltas to a sync or async consumer; ACP refuses it before launch. |
| `interfaces/web/` | The `garuda web` dashboard: read past runs, and talk to an agent. `security.py` — Host/Origin/token gate (its own, because `interfaces/server.py` blanket-refuses browsers). `http.py` — threaded stdlib server + static, validating lengths and header security before body reads; refusals with unread bodies close the connection. `routes.py` — pure `dispatch`, so routes test without a socket. `reads.py` — the read model over `SessionStore` + the trajectory reader, plus the `ReaderCache` whose lock spans `refresh()` (a shared reader appends its tail twice otherwise). `overview.py` and `today.py` — Home's sessions, and its figures since the reader's midnight. `tail.py` — shared bounded byte-offset windows for polling and SSE; complete lines above 4 MiB are scanned past at a newline (counted as malformed by polling and SSE skip notices), while torn final lines retain their cursor. `routes.py` ends SSE when a finished session delivers no records and makes no cursor progress, including a torn final append. `live.py` — conversations: the workspace allowlist, the permission ceiling, the turn lifecycle and cancellation. `grounding.py` — an uploaded file or fetched page becomes a workspace file the agent reads with its own tools; URLs go through `tools/web.py`'s SSRF-vetted fetcher, never a second one. `approvals.py` — parked approvals; the only thread-and-loop code here, so read its docstring before touching it. `static/` — no-build frontend; `views_trajectory.js` is the trace view, where a turn renders as in/thinking/says/does, tool colour carries the *family* rather than the outcome, and the turn timeline and gate lane are one CSS grid so alignment cannot drift. Checked by executing it in Chrome — see `tests/browser/`.  `runtimes.py` — pure runtime controls (picker, health, handoff preview/prepare, diff timeline, recovery reports) behind the `/api/runtimes` and `/api/runs/<id>/{handoff,diff,recover}` routes. |
| `observability/` | `trajectory.py` — rebuilds turn structure from an `events.jsonl` (one reader for local sessions and Harbor trials alike); `tracing.py` — spans. `lanes.py` — cross-runtime lanes over unified segments (identity, native refs, authority, cursors, handoff/recovery) plus a versioned, whitelisted, secret-scrubbed export; historical logs read with zero lanes. The adapter attaches its tenure and advances cursors when bound to a session store, so lanes populate from execution. `runtime_metrics.py` — per-adapter phase timings with triage buckets (native accounting untouched; constructed at the shared runtime boundary for every run); `support.py` — redacted support bundles with kind tallies and recursive scrub, never payloads, behind a documented CLI/SDK entry point. `reported_cost.py` — what external harnesses said their sessions cost, counted once per harness session from its running total (#1271); `reported_baseline.py` — what those sessions had reported before the range, looked up in every month kept, and which sessions lost that part (#1272); `usage_overview.py` — the Usage page's glance figures: which figure may lead, the split by model and day, speed of native calls (#1272); `usage_history.py` — all-time figures, each append-only ledger file read once per process and then only what was added; `acp_usage.py` — which adapter versions' turn tokens are proved and recorded; `event_log.py` — the ACP event trail of a session, rotated by size; `trace_detail.py` — how much of an external harness's run that trail keeps (`observability.trace_detail`, user settings only). |
| `plugins/` | `hooks.py` — lifecycle hooks and the post-result reminder observation point. `reminders.py` — bounded declarative settings validation, global/project trust filtering, and per-run matching, deduplication, injection budgets and text-free audit counts. `core/run_state.py` shares one reminder state between the runner and steering; only `steering.flush` delivers its advisory notes between turns. Trajectory inspection projects the latest count snapshots per run/rule/source. |
 | `acp/` | `server.py` buffers partial NDJSON across reads, ignores blank lines and refuses incomplete EOF; its package export is lazy to preserve warning-free module execution. `protocol.py` — the owned ACP v1 wire subset (JSON-RPC + newline-delimited framing; one line, complete or partial, is bounded at 16 MiB; numeric version pin, typed transport failures). `catalog.py` carries optional bound role definition metadata into the adapter; `adapter.py` records each attempted outbound request hash/character count with a fresh sending execution id through the source-free `outbound_prompt` runtime event. This measures host request text, not the external internal system prompt. `client.py` — one managed agent subprocess: minimal child env, process-group launch, stderr diagnostics off the protocol stream, deadlines, drained cancel notifications, queued agent-initiated requests, launch-after-close refusal, reader buffer cap, and guaranteed reap. `authority.py` — capability negotiation (recorded intent from Garuda extension fields, not an enforced boundary) assigning exactly one owner per tool family (strict policies refused, safe agent-sandbox defaults; every construction/restore path validates all families present with exactly one valid owner), with snapshot round-trips into session capability records. `normalize.py` — the stateful per-session ACP normalizer over v1 `sessionUpdate` payloads (message/thought chunks as content blocks, tool calls whose content carries diffs, v1 stop reasons; unknown kinds kept as informational events): causal ordering (calls before their updates), partials preserved exactly once, turn-close vs session-terminal rules, raw records as redacted session-local diagnostics. `adapter.py` — the generic `AcpRuntime` every adapter runs the shared conformance suite through (launch, version-checked handshake, negotiation, streaming prompt, v1 `session/request_permission` answered once with `allow_once`/`reject_*` or `cancelled` — never widened to `allow_always` — refusal of unadvertised client methods, cancel, close). `fake_agent.py` — the deterministic `python -m` test server with capability/streaming/approval/diff/malformed/slow/exit/resume/mismatch profiles (the public set is pinned by name in tests, unknown profiles rejected); stdio only, isolated from workspaces and credentials. `replay_agent.py` (#1277) plays the harness's side of a recorded real session and stops at the first message from Garuda that differs; `session_replay.py` holds the recorded scenarios, runs them through `AcpRuntime` and compares the result with the stored one ([Session recordings](development/session-recordings.md)). `broker.py` — the one approval path: FIFO presentation to attached answerers, withdrawal on settlement and digest-bound requester attribution with an effective requester ceiling recheck; engine ceilings applied to native and ACP requests, parked approvals with timeout and disconnect denial, every outcome persisted to the session (audit-write failure denies), attachable answerers (interactive prompt or headless deny-all), strict-policy gaps reported before anything runs; every parked request carries a digest, the ceiling fingerprint and its source, and an expiry, and every channel's allow is rechecked against them when it arrives (a changed ceiling or late answer denies, a digest-naming answer must match); an answerer's falsy `Unanswered` records `timeout`/`disconnected` instead of a deny, cancellation records `cancelled` and unparks, and ids carry a random suffix so brokers in one session never overwrite each other's records; ACP brokers record `ceiling_source: acp-request:not-screened` because Garuda's ceiling does not screen vendor tools; `run_agent_task` installs the session broker on the engine so facade runs share it. `approval_channel.py` (B.8) — the file-backed channel: each parked approval is published owner-only and fsynced, bound to session, approval id, request digest, nonce, expiry and a ceiling fingerprint; an answer appears by exclusive `link` (complete or absent, one writer); replayed, foreign, modified, symlinked, partial or expired answers and a ceiling change deny; one exclusive decision record per approval, and a delivery reserved but never acknowledged (a crash) is never resent. `allow_list.py` (#861) — the shell commands a role lets its harness run without a person; `fetch_policy.py` — the public-URL rule for a delegate worker's `fetch` asks; `repeat_watch.py` (#1206) — ends a harness turn that repeats one failing call, when a flow opts in; `decision_audit.py` — the bounded `decision-audit/` trail beside the authoritative records. `options_probe.py` (#714) — a no-prompt probe that starts an adapter in an empty scratch folder, opens a session and checks a role's model, then effort and mode, as a launch would; unknown on any failure. It backs `role.model_unavailable` fallbacks and `garuda config check --probe` (`interfaces/config_check.py`). `login_probe.py` — the documented login check run exactly as the manifest says (closed stdin, minimal env, timeout, bounded output), concluding authenticated / logged out / failed / timeout / unrecognized / no probe, with a 60 s cache of conclusions only. `catalog.py` — built-in stubs plus discovery (executable, probed version, login state, capabilities, setup guidance) that never logs in, installs, or reads tokens; malformed trusted settings refuse discovery rather than clear disablement, disabled built-ins remain visible, and `builtin/` holds the user-authenticated vendor manifests (Claude Code, Codex, Cursor, OpenCode, Pi, Goose, and oh-my-pi's `omp acp`, the last proved by a no-prompt spike only), which `agents/setup.py` merges into the trusted catalog under global overrides; `adapter_for_discovered` binds the executable a discovery record accepted into the launch argv, with no second `PATH` lookup. |

`tools/python_codemod.py` owns the opt-in `python_codemod` preview/apply lifecycle.
Immutable previews live only in the calling `ToolContext`, bound to its session
and Environment instance. `tools/python_rewrite.py` implements the declarative
`rename_import` transformation with host AST/tokenize positions and conservative
binding checks. It never executes source or launches a workspace interpreter.
The Environment's optional `read_bytes(max_bytes=...)` capability bounds reads;
existing calls keep their defaults. Local/tmux read bounded binary streams,
Docker/remote/Harbor use bounded shell byte transport, and sandbox/health wrappers
forward the limit. An Environment without that capability refuses preview.
Apply screens all paths through ordinary permissions, validates every original
digest before mutation, verifies each write, and attempts verified restoration
of all attempted files on failure or cancellation. It reports failed restoration
as unknown; it provides no isolation from concurrent external writers or crashes.

### Dashboard modules

The server side of `garuda web`, in `interfaces/web/`. The row above covers the files not
listed here.

| File | Owns |
|---|---|
| `wire.py` | The request and response types; it imports nothing. |
| `session_index.py` | The cached session list every list page starts from. |
| `resilience.py` | One damaged session record is skipped and counted, never a failed page. |
| `warmup.py`, `discovery.py` | Fill the caches at start, and share one harness discovery between pages for a short while. |
| `overview.py`, `today.py` | Home: its sessions, and today's figures. |
| `activity.py` | The Activity list: one status word per run. |
| `flows.py`, `scenarios.py` | The Flows library, and starter previews and starts. |
| `flow_picture.py`, `orchestrate.py` | The live picture of a flow, and an orchestrate step's task table. |
| `operation_approvals.py` | Approvals of flows and runs this dashboard started, beside the ones from session files. |
| `connections.py` | The Connections page: one card per subscription or harness, and who uses it. A pure read. |
| `runtime_login.py`, `terminal_prompts.py` | Run a vendor's own login or logout command in a pseudo-terminal, and turn its question into buttons. No credential is read or stored. |
| `providers.py`, `usage_limits.py` | The Providers cards, and how close each harness is to its limit on the Usage page. |
| `chat_runtimes.py` | Which external harnesses a chat can run on. |

The pages are in `static/`. `index.html` holds the navigation, and `router.js` maps a
route to its view:

| Place | Route | Scripts |
|---|---|---|
| Home | `#/` | `views_home.js` |
| Start, with Flows, Starters and Chat | `#/start`, `#/flows`, `#/starters`, `#/chat` | `views_start.js`, `views_flows.js`, `views_scenarios.js`, `views_chat.js` |
| Activity, with Numbers | `#/activity`, `#/runs` | `views_activity.js`, `views_runs.js`, `runs_charts.js` |
| A run | `#/sessions/<id>`, `#/runs/<id>` | `views_run.js`, `views_sessions.js`, `views_trajectory.js`, `views_flow.js`, `flow_picture.js`, `views_orchestrate.js` |
| Usage | `#/usage` | `views_usage.js` |
| Connections, with Setup, Providers and Runtimes | `#/connections`, `#/setup`, `#/providers`, `#/runtimes` | `views_connections.js`, `views_runtimes.js` (Providers and Runtimes), `views_sessions.js` (Setup) |
| Every page | the top bar, and `#/inbox` for the Approvals page | `approvals_sheet.js`, `quick_search.js`, `login_dialog.js`, `core.js`, `charts.js`, `app.css` |

[Dashboard design](development/dashboard-design.md) has the rules for the pages.

## Working on it

ACP adapters use stable v1 NDJSON with bidirectional JSON-RPC. The shared
client rejects malformed records, sends an explicit failure for unhandled
agent-to-client requests, and passes absolute session roots and content blocks
to installed vendor adapters; it does not silently fall back to the legacy
private framing.

```bash
pip install -e ".[dev]"
pytest tests/ -v
ruff check garuda/

garuda run -t "List files in the current directory"          # interactive posture
garuda run -t "..." --mode eval --model openrouter/deepseek/deepseek-v4-flash-0731   # full gate stack
```

`scenarios/background.py` binds owned background capsules, reserved sessions and
v2 launch intents to the existing queue before spawning. Its read-only projector
requires agreeing strict session/launch/queue/closure evidence and never compiles,
enqueues or launches on a duplicate or restart. An exactly bound live claim
publication projects as nonterminal `admission.pending`; if metadata advances
during that read, the projector rereads the queue before classifying it. This does
not establish dispatch or execution, and dead, mismatched, corrupt or separately
quarantined evidence keeps its fail-closed status. `scenarios/background_worker.py`
waits without workspace ownership, validates the frozen plan and sources, claims
and dispatches once, then publishes closure only after workspace and queue release.
`runtime/queue_capacity.py` lends the activated queue reservation to one actual
issued child; ordinary capacity loans still refuse queue slots. The coordinator
checks completed retained loan ownership before returning capacity. Background
children install their session broker with an external file answerer; native and
ACP requests can outlive the server and retain existing timeout/audit delivery.

Native permission engines attach to the session broker through
`interfaces/run_guard.py::install_session_broker`. Non-ASK dispatch decisions
append observations with `via: policy`, the deciding rule category/index or
mode, and the effective ceiling fingerprint to the session’s `decision-audit/`
JSONL trail. Host-side writes run off the event loop under a cross-process lock
inside the existing session directory (a deleted session is never recreated);
rotation retains at most two 1 MiB segments. Arguments are omitted, no inbox
request is published, and observation failures never change policy outcomes.
Hook rewrites receive their own decision. `runtime/native.py` publishes pending
broker requests as runtime events and routes `permission_response` through their
session/runtime/digest binding; a cancel disconnects the asks parked at that
moment and denies later asks in the same turn, and an answer that arrives while
the cancel is pending settles its request as a deny instead of being refused.
Callback-only, foreign and replayed answers deny with a separate observation
in that same bounded trail, so they cannot overwrite the request’s outcome.
`acp/server.py` forwards these bindings and lets `session/approve` settle the
same editor request without a second answer; an editor answer it cannot bind
becomes a deny for that request rather than a request left parked to time out.
Permission-free native handoff bridges skip broker installation; other native
bridges install it before creating session metadata. The server
keeps pumping events while permission requests wait, retires waits on native
`approval_settled` lifecycle events or turn termination, denies client errors,
and ignores late or unmatched response ids. Delegated engines inherit the
parent's audit owner and record their effective ceiling, whose fingerprint
includes both parent and child.
Collection workers retain their separate parent/child checks and audit each
check actually evaluated through that session owner.

`workspace/text_reads.py` owns the optional bounded UTF-8 range/tail protocol,
page evidence, and chunked local scanner. `LocalEnvironment` owns asynchronous
cancellation settlement; sandbox delegates after checking its ordinary real-path
policy. `tools/files.py` renders bounded pages or the explicit legacy fallback.
A page can carry `content_sha256`, the digest of the whole file's text as
`read_file` returns it, hashed in the same pass (`digest=True` streams to EOF
with bounded memory); `read_file` derives its source version from it and reports
the version as unknown when a tail/bounded read did not cover the whole file.
Outlines always parse the full `read_file` text, never a page.
