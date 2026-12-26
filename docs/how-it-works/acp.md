# How Garuda drives another harness over ACP

Garuda runs Claude Code, Codex and other coding agents as child processes and talks to them over the Agent Client Protocol (ACP), turning everything they say into its own event vocabulary.

```mermaid
flowchart TD
  manifest["Runtime manifest: claude, codex and others"] --> launch["Launch the harness: minimal environment, own process group"]
  launch --> hs["Handshake: initialize, then session/new"]
  hs --> mode["Check the harness's permission mode"]
  mode --> prompt["session/prompt: one per turn"]
  prompt -- "streams session/update" --> events["Garuda events in the session trail"]
  prompt -- "asks session/request_permission" --> ask["Approval broker answers once"]
  events --> stop["Stop reason, usage and limits recorded"]
  ask --> stop
  stop --> close["Close: SIGTERM, then SIGKILL"]
  click manifest "../../guides/external-harnesses/" "Connecting harnesses over ACP"
  click mode "../../guides/external-harnesses/#native-and-acp-behavior-differ" "Native and ACP behavior differ"
  click events "../../harness/sessions/#external-harness-sessions" "External harness sessions"
  click ask "../../harness/permissions/#who-answers-ask" "Who answers ask"
  click stop "../../guides/external-harnesses/#usage-and-limit-sources" "Usage and limit sources"
```

## In one paragraph

An external harness such as Claude Code or Codex is a separate program with its own login, model and tools. Garuda starts it as a child process and speaks JSON-RPC to it over stdin and stdout. Each turn is one `session/prompt`. While the harness works, Garuda turns its stream of updates into the same kinds of event a native run records, and answers each permission request once, never with "allow always". When the turn ends, Garuda records why it stopped, what usage the harness reported, and whether it hit a usage limit. Garuda never reads the harness's credentials.

**In brief**

- A harness is a separate program (for example `codex-acp` or Claude's ACP adapter). Garuda launches it with a minimal environment, in its own process group, and speaks JSON-RPC to it over stdin and stdout.
- Each run goes through a fixed sequence: launch, `initialize`, `session/new`, a check of the harness's permission mode, then one `session/prompt` per turn.
- Every `session/update` the harness streams is normalised into a small set of `RuntimeEvent` kinds, so native and external trails read the same way.
- The harness asks before it acts. Garuda answers each `session/request_permission` exactly once, and never with an "allow always" option.
- The turn's stop reason, any usage report and any usage-limit error are recorded on the Garuda session.

## Terms used here

- **ACP** (Agent Client Protocol): a JSON-RPC protocol between a client (Garuda) and a coding agent. Garuda speaks version 1 (`ACP_VERSION = 1` in `garuda/acp/protocol.py`).
- **Harness** or **runtime**: the external agent. Garuda calls the in-process loop the `native` runtime; everything else is an ACP runtime.
- **Adapter**: the class `AcpRuntime` in `garuda/acp/adapter.py`. It owns one harness process for the length of a session.

## Where a harness comes from

Garuda does not search for agents on its own. A runtime is a manifest: the built-in ones live in `garuda/acp/builtin/` (`claude.json`, `codex.json`, `cursor.json`, `opencode.json`, `pi.json`, `goose.json`, `omp.json`), and your user-level configuration may add more. Here is part of the Codex manifest:

```json
{
  "runtime_id": "codex",
  "kind": "acp",
  "command": ["codex-acp"],
  "capabilities": ["prompt", "cancel"],
  "version_args": ["codex-acp", "--version"],
  "auth_probe": {"argv": ["codex", "login", "status"], "authenticated_pattern": "Logged in using", "unauthenticated_pattern": "Not logged in"}
}
```

`garuda/runtime/registry.py` states the trust rule: only the user's global configuration may authorise an executable. A project's configuration can name a registered runtime id and narrow its capabilities, but it can never define a command. Manifest keys that would carry secrets (`env`, `token`, `api_key`, `auth` and similar) are rejected by name. Disabling a runtime is also global-only (`disabled_runtimes`, read in `garuda/acp/catalog.py`). An unknown or disabled runtime is refused before anything launches.

To see what Garuda discovered for one runtime (executable, version, login state):

```bash
garuda runtime inspect codex
```

## The run, in order

```mermaid
sequenceDiagram
    participant G as Garuda (AcpRuntime)
    participant H as Harness process
    G->>H: launch (minimal env, own process group)
    G->>H: initialize {protocolVersion: 1}
    H-->>G: agentCapabilities
    G->>H: session/new {cwd, mcpServers}
    H-->>G: sessionId, configOptions, modes
    G->>H: session/set_config_option (when a mode or model is set)
    G->>H: session/prompt
    H-->>G: session/update ... (streamed)
    H->>G: session/request_permission
    G-->>H: allow_once / reject / cancelled
    H-->>G: prompt result {stopReason}
    G->>H: close: SIGTERM, then SIGKILL
```

### 1. Launch

`AcpProcess.launch` in `garuda/acp/client.py` starts the command from the manifest with stdin and stdout as pipes and `start_new_session=True`, so the harness and its children share a new process group. The child does not inherit Garuda's environment. `child_environment` builds a short explicit one: `PATH`, `HOME`, `USER` (Claude Code on macOS needs the account name to find its Keychain login), `LANG=C.UTF-8`, and Garuda's lineage token, which recovery later uses to prove no descendant outlived a dead owner. Vendor settings such as `CODEX_HOME` are deliberately not passed. Garuda never reads the harness's credentials; the harness keeps its own login.

stderr is drained separately into a bounded ring used only for diagnostics. It never mixes with the protocol stream. When the harness exits, Garuda waits at most about 2 seconds (`PIPE_DRAIN_TIMEOUT`) for stderr to close, then reports the exit with its code and the stderr read so far. A process the harness started that still holds the pipe therefore cannot keep a call or turn waiting.

### 2. Handshake

Messages are newline-delimited JSON, one JSON-RPC 2.0 object per line, each capped at 16 MiB (`MAX_FRAME_BYTES`). A line that is not valid JSON, cannot be decoded (for example an integer longer than Python's 4300-digit limit, or nesting too deep to parse), is not an object, or does not declare `jsonrpc: "2.0"` is a protocol error: the client fails its pending calls at once and `garuda.acp.server` exits with code 2.

`initialize` sends `protocolVersion: 1` and empty `clientCapabilities`. If the harness answers with a different version the start fails there, "never mid-session". Startup calls (`initialize`, `session/new`, `session/load`, option sets) share a handshake deadline, 30 seconds unless the caller sets one.

Because Garuda advertises no `fs` or `terminal` capability, the harness runs its own tools. Any agent-to-client request other than `session/request_permission` gets a JSON-RPC "method not found" error. `garuda/acp/authority.py` still records which side owns each tool family (edit, terminal, MCP, approvals), but its docstring is honest about it: this is negotiated intent, not an enforced boundary.

`session/new` sends the absolute working directory and an `mcpServers` list. That list is empty unless the run offers Garuda's consult tool; your own MCP servers are not forwarded, so configure them in the harness. Garuda keeps the `configOptions` and `modes` the harness reports.

### 3. Securing the permission mode

Harnesses have their own permission modes (plan, ask-before-edits, bypass and so on). Before the first prompt, Garuda makes sure the mode cannot do more than the run is allowed. A `garuda.yaml` role may set model, effort and a `harness_mode`; these go out as `session/set_config_option` calls, but only on adapter versions where those options were proven (`garuda/runtime/roles.py`). Then `check_mode` compares the mode the harness now reports with the authority the run requires. A broader mode, a mode Garuda cannot classify, or no reported mode at all refuses the run before the prompt. The only exceptions are a run that explicitly requires `yolo` (nothing can exceed it), and a read-only run confined in Docker, where the read-only mount is what stops writes.

A run with no role still gets this check: `AcpRuntime.prompt` calls `secure_mode` itself if nothing did, with a default ceiling of `smart`.

### 4. The prompt and the event stream

`prompt` moves the adapter from `IDLE` to `RUNNING`, sends `session/prompt` with one text content block, and then loops. Every 50 ms it drains notifications and agent requests and feeds each `session/update` to `AcpNormalizer` (`garuda/acp/normalize.py`). The prompt call itself has no client-side deadline; a turn is bounded by whoever called it.

The normaliser maps ACP update kinds onto `RuntimeEventKind` (`garuda/runtime/events.py`):

| ACP `sessionUpdate` | Garuda event |
| --- | --- |
| `agent_message_chunk` | `message` |
| `agent_thought_chunk` | `message` with a `thought` field, kept apart from the reply text |
| `tool_call`, `tool_call_update` | `tool_call`, `tool_result` |
| `usage_update` | `message` carrying a `usage` payload |
| `plan` | `message` with a bounded summary: counts by status and the current step |
| anything else | an informational `message`, never dropped |

It enforces ordering rules every reader depends on: `seq` never repeats, a tool call is always emitted before its updates (early updates are buffered), and the terminal lifecycle event is always last. Raw updates are not stored. The adapter appends only allowlisted evidence fields to `acp-events.jsonl` in the session directory, size-rotated at 64 MiB per file, so a long step's trail stays bounded.

An optional silence watchdog (used by flow steps with limits) ends a turn when the harness sends nothing for a set time. A parked approval or any traffic resets the clock.

An optional repeat watch (`garuda/acp/repeat_watch.py`, turned on for flow steps by `flows.protections`) reads the same updates. A harness runs its own tools, so Garuda cannot block one of its calls; it can only notice repeats. When one tool call has failed 5 times in one turn with the same input and the same outcome, the adapter ends the turn as failed with reason `repeated_failure`. The watch follows the native repeat guard's rules: waits, network calls and process probes are never counted, and the counts start again after a call that may have changed something and at the start of every turn. [How one step runs for hours](long-steps.md) covers what a flow does next.

### 5. Approvals

When the harness wants to run a command or edit a file, it sends a `session/request_permission` request with a tool call and a list of options. `_on_agent_request` handles it:

1. A malformed request, or a repeat of one still pending, gets a JSON-RPC error.
2. The request becomes an approval id and an "action" string. The action holds the title, kind, tool call id and a SHA-256 digest of the whole request, so two different requests never share one approval record and nothing raw is persisted.
3. A request to leave plan mode while the harness reports `plan` is refused by Garuda itself, whatever any handler would say. The plan it carries becomes the turn's reply.
4. Otherwise Garuda emits an `approval_request` event and decides: a command allow-list (if the step has one), a confined read-only policy (Docker runs), or the approval handler.

The handler is usually the session's `ApprovalBroker` (`garuda/acp/broker.py`), the same broker native tool approvals use. It screens the action against the permission engine's ceiling: allow, deny, or park it where the CLI, dashboard and SDK can answer it. Every outcome is audited. With nobody to answer (a headless run, or an SDK run with no handler), asks are denied at once rather than left hanging.

The answer picks an option from the harness's list. `_pick_option` takes `allow_once` for yes and `reject_once` or `reject_always` for no. Garuda never chooses `allow_always`; if no `allow_once` option exists, the answer is `cancelled`. When a turn is cancelled, every open permission request is answered `cancelled`, as ACP v1 requires.

### 6. Stop reasons

The prompt result must carry a `stopReason`. The normaliser maps the ACP v1 values:

| Harness `stopReason` | Turn state | Session after |
| --- | --- | --- |
| `end_turn`, `max_tokens`, `max_turn_requests`, `refusal` | `completed` | open for the next prompt |
| `cancelled` | `cancelled` | closed |

A `completed` turn state says only that the harness ended its turn. It does not say the work is done. The flow engine reads the raw reason: a step whose turn ended `refusal` stops with `flow.step_refused` and is never recorded as done, and with `flows.protections` a plain step cut off twice by `max_tokens` or `max_turn_requests` stops with `flow.step_cut_off` (`garuda/flows/long_step.py`, `garuda/flows/engine.py`).

An unknown stop reason is a protocol error: the adapter fails and reaps the process rather than guessing. The raw reason is kept as `raw_stop_reason`. A `cancelled` stop after Garuda denied something is recorded as `permission.denied`. Transport failures close the turn as `failed`.

### 7. Errors and usage limits

A JSON-RPC error from the harness becomes a typed exception in `garuda/acp/protocol.py`. One type matters for long runs: `AcpUsageLimitError`, whose message starts with `harness.limit_reached`. It is raised when Codex reports `codexErrorInfo: usageLimitExceeded`, when Claude's adapter reports `errorKind: rate_limit` or uses one of Claude Code's known usage-limit phrasings, or when the text says the usage limit or quota is exhausted. A disk quota (`EDQUOT`, "os error 122") is never read as an account limit. Error detail is redacted and bounded to 500 characters. If the harness reported a reset time (`resetsAt`), the validated epoch-seconds value rides on the error. [How quota recovery works](quota-recovery.md) picks it up from there.

### 8. Usage reports

Usage is a snapshot, not a bill. `_on_usage` keeps only plain numbers: context used and size, a USD cost when the harness reports one, the model name (Claude), and Claude's rate-limit snapshot (status, reset, window). After each turn, `record_turn_acp_usage` in `garuda/observability/usage.py` stores the turn's last report on the session and folds all of them into a `usage_summary`. It runs even when the turn failed, so a failed turn keeps the cost its harness reported.

The reported cost is a running total, so `garuda/observability/reported_cost.py` counts only what each report adds to the highest one before it. The answer to `session/prompt` can also carry the turn's token counts. They are recorded per turn only for adapter versions listed in `PROVED` (`garuda/observability/acp_usage.py`), each with captured evidence.

### 9. Close

`AcpProcess.close` terminates the whole process group: SIGTERM, a 5-second grace, SIGKILL, a 3-second grace, then a bounded check that no member remains. Repeated closes share one cleanup result. The docstring is careful here too: this is a cleanup guardrail, not confinement. A descendant that starts its own session has left the group.

## Resume

Resuming never reopens the old Garuda session. It starts a new session linked to the old one (`resumed_from`), and `plan_resume` in `garuda/runtime/resume.py` picks how, before anything starts:

- **acp**: the adapter version is listed in `PROVEN_LOAD` and has not changed, so a new process reloads the harness's own session with `session/load`.
- **brief**: everything else. The new session gets a bounded brief of the old one, attached as data (`resume_mode: brief`). Nothing of the old transcript crosses.

Claude Code and Codex declare `loadSession` but it was never proven, so `PROVEN_LOAD` is empty and both resume through a brief today. A session whose owner is still alive refuses to resume.

```bash
garuda run --resume latest --as claude -t "Finish the remaining TODOs"
```

## Why it works this way

- **Least authority by default.** The minimal environment, the global-only manifest trust, and the mode check before the first prompt all exist so a harness cannot quietly run with more power than the run was given. A harness whose default mode is broader than the run refuses rather than runs.
- **One approval path.** Native tool asks and ACP permission requests go through the same broker, so parking, timeouts, disconnect handling and the audit trail behave the same everywhere.
- **Narrowest answer.** Answering `allow_once` and never `allow_always` means one approval covers one action. A later action asks again.
- **Fail closed on the unexpected.** Unknown stop reasons, malformed frames and orphaned tool updates fail the turn and reap the process instead of leaving a half-understood harness running.
- **Typed limits.** A usage limit gets its own error type and code, so a flow can wait for the reset instead of treating it as an ordinary failure.

## Next steps

<div class="grid cards" markdown>

-   :material-transit-connection-variant: **Next explainer: how a flow runs, step by step**

    ---

    How flow steps launch harnesses, and what the engine writes down.

    [:octicons-arrow-right-24: Read it](flow-engine.md)

-   :material-connection: **How-to: connect a harness**

    ---

    Install and log in to Claude Code, Codex and others, then run a task on one.

    [:octicons-arrow-right-24: External harnesses](../guides/external-harnesses.md)

-   :material-sitemap: **How-to: workflows**

    ---

    Run steps on the subscriptions you already pay for.

    [:octicons-arrow-right-24: Workflows](../workflows/index.md)

-   :material-timer-refresh: **How quota recovery works**

    ---

    What happens after a harness reports `harness.limit_reached`.

    [:octicons-arrow-right-24: Read it](quota-recovery.md)

</div>

Also: [routing and handoff](../features/routing-and-handoff.md), [how a tool call gets screened](permissions.md) (the permission engine behind the broker), [how the SDK maps onto the runtime](sdk.md) (`runtime=` in the Python SDK).
