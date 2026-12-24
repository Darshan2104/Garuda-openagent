# How sessions are recorded and resumed

What Garuda writes to disk while a native run works, and how a later run continues from it without trusting stale facts.

```mermaid
flowchart LR
  run["garuda run or garuda chat"] -- "writes as it works" --> dir["Session directory: meta.json, events.jsonl, messages.json, state.json"]
  run -- "holds while it edits" --> lease["Workspace lease: one editor at a time"]
  dir -- "--resume" --> resumed["New session that continues the saved conversation"]
  dir -- "--fork" --> fork["New session from an earlier point; inherited facts marked stale"]
  dir -- "--with" --> brief["A short brief attached to another run"]
  click run "../../harness/run-and-chat/" "Run and chat"
  click dir "../../harness/sessions/#what-is-recorded-about-a-session" "What is recorded about a session"
  click lease "../../harness/workspaces/#when-a-run-dies" "When a run dies"
  click resumed "../../harness/sessions/#resume-a-conversation" "Resume a conversation"
  click fork "../../harness/sessions/#fork-from-an-earlier-point" "Fork from an earlier point"
  click brief "../../harness/sessions/#reuse-what-another-session-did-briefs" "Briefs"
```

## In one paragraph

Every native run is saved as a session: a directory with the run's metadata, an event log, the full message list and a small working-state card. Events are appended as they happen and the rest is saved at the start of each turn, so a killed run loses at most the turn in progress. Resuming never reopens the old session. It starts a new one that loads the saved messages and links back to the old one, after proving the old run is no longer alive. A lease file makes sure only one session edits a workspace at a time.

**In brief**

- Every run gets a session directory. Events are appended as they happen; the transcript and working state are saved at the start of every turn.
- Every write that replaces a file goes through a temporary file and a rename, so a crash never leaves a half-written record.
- Resuming starts a **new** session linked to the old one. Recovery first proves the old run is not still running.
- A fork copies part of a finished session's transcript into a new session and marks every inherited fact as stale.
- One workspace has at most one live editing session at a time, enforced by a lease file with a heartbeat.

## Where sessions live

`garuda/core/sessions.py` owns the store. The root is `~/.agent/sessions` (or `~/.garuda/sessions` on older installs), and `GARUDA_SESSIONS_DIR` overrides it. Each session is one directory named by its id:

| File | What it holds | When it is written |
| --- | --- | --- |
| `meta.json` | task, model, agent, workspace, project id, name, status, state, usage, timestamps | at start, on every change, at finish |
| `events.jsonl` | one JSON line per event | appended live, line by line |
| `messages.json` | the full message list, tool calls included | at the start of each turn and at finish |
| `state.json` | the working-state card: files touched, checks run | at the start of each turn |
| `launch.json`, `worker.log` | background runs only: the launch description and a bounded worker log | at queue time and while the worker runs |
| `subagents/` | event logs of nested runs | when a subagent runs |

A session id must be a single safe path component: letters, digits, `.`, `-` and `_` only. `SessionStore.session_dir` checks this before building any path, because ids can arrive from remote clients and must never escape the store.

## Recording a run

```mermaid
sequenceDiagram
    participant R as run facade
    participant S as SessionStore
    participant E as EventStore
    participant L as turn loop
    R->>S: begin(): create dir, meta.json (state: live, working)
    R->>E: attach_persistence(events.jsonl)
    loop every turn
        L->>S: checkpoint_messages() and checkpoint_state()
        L->>E: append(model_response, tool_call, tool_result, ...)
    end
    R->>S: finish(): messages.json, status, final message, usage, state
```

### Start

`SessionStore.begin` creates the directory and the first `meta.json`. It also assigns a project id and a session name, unique within that project, so you can later refer to the session by name. Every `meta.json` write holds an exclusive lock (`meta.json.lock`) and replaces the file atomically, so a concurrent reader such as the dashboard never sees half a document.

### Events

`EventStore.append` in `garuda/core/events.py` adds an event to memory and immediately appends one line to `events.jsonl`. The file is opened, written and closed per event. Each line has the same four keys; this is the shape of a tool call:

```json
{"type": "tool_call", "timestamp": "2026-12-01T10:15:02.418Z", "session_id": "<session>",
 "payload": {"id": "call_1", "name": "bash", "arguments": {"command": "pytest -q"}, "turn": 3}}
```

Event types include `session_start`, `user_message`, `model_response`, `tool_call`, `tool_result`, `permission_ask`, `summarization`, `budget`, `verification`, `reminder` and `session_end`. If the disk is full, the run logs a warning and continues. When the file is read back, a torn final line from a crash is skipped instead of making the whole log unreadable.

### Checkpoints

At the start of each turn, after any compaction, the loop calls `save_checkpoint` (`garuda/core/run_state.py`). That writes `messages.json` and `state.json` through a temporary file and `os.replace`. A run killed mid-turn can therefore resume from its last completed turn.

`state.json` exists because the transcript is not enough. After compaction, older messages are summarised, and the working-state card is the remaining record of which files were changed and which checks passed (see [How the harness manages context](context.md)).

### The four facts about a session

A single status word could not tell "still running" from "killed while running". `garuda/runtime/session_state.py` keeps four independent facts in `meta.json`:

| Fact | Values |
| --- | --- |
| `process` | `starting`, `live`, `exited`, `missing`, `unknown` |
| `work` | `queued`, `working`, `waiting`, `done`, `stopped` |
| `outcome` | unset while work is active; then `completed`, `failed`, `refused` or `cancelled` |
| `verification` | `passed`, `failed`, `unavailable` or `invalidated`, with the authority that produced it |

*Crashed* is never stored. It is derived: the process has exited or gone missing while the work is still active and no outcome was recorded. The model's own completion check is recorded separately as a self-check and never counts as verification.

### Finish

`SessionStore.finish` writes the final `messages.json`, then merges the status (`success` or `failed`), turn count, the first 2,000 characters of the final message, usage, the final state, and any metrics and acceptance results into `meta.json`.

An interrupted run is saved too. Ctrl-C or SIGTERM during `garuda run` ends it with exit code `130` or `143` and status `cancelled`. Ctrl-C while `garuda chat` is working cancels that turn and ends the chat the same way: the session is saved as `cancelled`, with the earlier turns' messages and the usage already recorded (`_persist_chat_session` in `garuda/interfaces/cli.py`). An ordinary error in one chat turn, such as a provider error, is reported and the prompt comes back.

## Finding a session again

`SessionStore.resolve` accepts a full id, a session name, a unique id prefix, or `latest`. Names, prefixes and `latest` are looked up within the current project; linked worktrees and symlinked paths count as the same project. A full id always resolves, and `--all-projects` widens the search.

## Resuming

`garuda run --resume latest -t "Finish the remaining TODOs"` continues a session. The work happens in `run_agent_task` in `garuda/interfaces/runner.py`:

1. **Select the source.** The reference is resolved and the source directory is bound for reading.
2. **Choose the workspace.** A session that ran in its own worktree goes back to that worktree. `--isolation` cannot be combined with `--resume`.
3. **Take the workspace lease** (see below). Another live editor on the same workspace refuses the resume here.
4. **Recover the source.** `recover` in `garuda/runtime/recovery.py` audits the old session. A live owner refuses. Leftover child processes whose recorded identity still matches are stopped. An ambiguous record refuses. A session an external harness now owns is never taken back.
5. **Rebuild context.** `build_resumed_context` loads the saved messages, **replaces** their system prompt with the current one, and appends your new task. Skills added since, an edited `AGENTS.md`, or a changed agent definition therefore take effect on resume.
6. **Restore working state** from `state.json`.
7. **Record the link.** The new session's `meta.json` gets `resumed_from: <old id>`. If a spend limit is set, its count continues from the old session's total. If the agent definition changed, an `agent_segment` entry records the old and new digests.

The old session is never modified. Each resume is a new session, so every session record describes exactly one run.

`--as <runtime>` with `--resume` continues on another runtime instead. That is also a new linked session, and it starts from the resumed session's brief rather than its full transcript.

## Forking

A fork copies part of a finished transcript into a fresh session, for example to try another approach from an earlier point:

```bash
garuda sessions fork-preview <session> --at 12
garuda run --fork <session> --fork-at 12 -t "Try the other approach"
```

`garuda/core/session_fork.py` applies these rules:

- The source must be a finished native session. Flow sessions and external-harness sessions have no message history to fork.
- The cut point moves back to the last complete tool-call batch. A tool call is never kept without its result.
- Every retained message is tagged as inherited with `evidence: "stale"`, and the new run is told that only the context was rewound. Files and processes were not restored, and earlier verification must be rechecked.
- A fork starts with zero spend. It cannot be combined with `--resume` or `--isolation`.
- The source files are hashed when the fork is prepared and checked again before the fork commits, so a source that changed in between refuses the fork.

`fork-preview` runs the same validation without starting any work.

## Background runs

`garuda run --bg -t "Fix the failing tests"` returns at once (`garuda/interfaces/bg_sessions.py`). It creates the session in state `queued`, writes `launch.json`, adds an entry to the durable queue (`garuda/runtime/queue.py`) and starts a detached worker process.

The worker checks its launch record, records its own process identity, and waits in first-in, first-out order **without** holding the workspace lease. When its turn comes, it claims a capacity slot from the same pool foreground runs use, then follows the ordinary `garuda run` path with the session id it was given. Its log goes to `worker.log`, which stops at about 1 MB.

`garuda sessions cancel <session>` removes a queued session from the queue. For a running one it sends SIGTERM to the worker's process group, but only after checking that the recorded process identity matches the live process, so a reused pid is never signalled.

A background run has no terminal to ask you for approval, so `garuda run --bg` denies a permission question at once, as every `garuda run` does. Only a run queued from the dashboard (**Queue in background**) *parks* its questions: `garuda approvals list <session>` shows them and `garuda approvals answer` replies. An unanswered request is denied after `approvals.park_timeout_sec`, which defaults to 300 seconds. [How a tool call gets screened](permissions.md) covers this in detail.

## Leases: one editor per workspace

`garuda/workspace/lease.py` stops two sessions from editing the same directory at once. A lease is a small JSON file in `~/.agent/leases` (`GARUDA_LEASES_DIR` overrides), keyed by the workspace's real path. It is never stored in the workspace itself.

- A session in `readonly` permission mode takes a **read-only** lease, which other readers share. Any other session takes a **mutating** lease, and only one live mutating holder is allowed.
- The lease is taken before the environment starts and before recovery, so a refused run has done nothing.
- The holder refreshes a heartbeat every third of the lease TTL (60 seconds by default). A missed heartbeat makes the lease *stale*, but staleness alone never lets another session take over. The old owner's child processes might still be writing.
- A dead owner's lease is reclaimed only by `garuda runtime recover --session <session>`, after the owner is proved dead and no process carrying its lineage token (`GARUDA_OWNER_LINEAGE`) remains. Linux reads that token from `/proc`; macOS, which has no `/proc`, reads it from one `ps` snapshot, so recovery can release a dead session's lease and capacity slot there too (`garuda/runtime/ownership.py`).
- A corrupt lease file refuses new leases until a person clears it.

Separate Git worktrees are separate workspaces by real path, so each gets its own lease. That is how parallel sessions edit one repository (see [How workspaces isolate commands](workspaces.md)).

## Why it works this way

- **Recoverability.** Live appends and per-turn atomic checkpoints mean a killed process loses at most the turn in progress, and no file is ever left half-written.
- **Honest history.** Resume and fork create new sessions instead of rewriting old ones. A fork marks inherited evidence as stale because a rewound conversation says nothing about the current files.
- **Safety under concurrency.** Leases, process-identity checks and "prove dead before reclaim" exist because a wrong guess here means two agents editing the same files, or a kill signal sent to an unrelated process.

## Next steps

<div class="grid cards" markdown>

-   :material-wall: **Next explainer: how workspaces isolate commands**

    ---

    Where commands and edits really run, and how worktree sessions are merged.

    [:octicons-arrow-right-24: Read it](workspaces.md)

-   :material-history: **How-to: sessions**

    ---

    List, inspect, resume, fork and run sessions in the background.

    [:octicons-arrow-right-24: Sessions](../harness/sessions.md)

-   :material-lifebuoy: **How-to: when a session crashed**

    ---

    What to run when a session ended without an outcome.

    [:octicons-arrow-right-24: Recover](../harness/sessions.md#when-a-session-crashed)

-   :material-book-open-variant: **Reference: `garuda sessions`**

    ---

    Every sessions subcommand and its flags.

    [:octicons-arrow-right-24: CLI reference](../reference/cli.md#garuda-sessions)

</div>

Also: [how the native harness runs a task](native-harness-loop.md) (where checkpoints sit in the turn loop), [how the harness manages context](context.md) (compaction and the working-state card), [how a tool call gets screened](permissions.md) (parked approvals).
