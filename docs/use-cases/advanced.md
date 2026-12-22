# Level 7 · Advanced

<span class="gd-level">Level 7</span> Run Claude Code, Codex and other
subscription-backed harnesses through ACP, move a session from one runtime to
another, let rules pick the runtime, and add a second model.

**After this level you can:**

- install a harness, check that it is ready, and run one task on it;
- hand a native session to a harness, take it back, or continue it on another runtime;
- route tasks to runtimes by rule and skip a harness that hit its limit;
- add a cheaper model for investigation, and use the debugging, code-cell and evaluation tools.

## Before you start

- **Garuda installed.** See the [Quickstart](../overview/quickstart.md).
- **For the external-harness recipes:** only the vendor CLI and its own login.
  [Install a harness](#install-a-harness) shows how.
- **For the native harness recipes:** a provider API key. Those are the recipes
  that start from or run Garuda's own native model loop (handoff from a native
  session, context forks, the collection model, the ACP editor server,
  debugging and code-cell tools, `--mode eval`); the facts line under each
  says so.

!!! danger "External harnesses are not confined by Garuda"
    An external harness runs as **its own process on your machine** with its
    own permissions. Garuda's run modes, permission rules, Docker and sandbox
    workspaces, and completion checks do not apply to it. Garuda records the
    session, approvals, and workspace changes. "Completed" means the harness
    ended its turn, not that Garuda verified the result.

## Recipes on this page

| Recipe | Use it when | Command |
|---|---|---|
| [See which external harnesses are ready](#see-which-external-harnesses-are-ready) | You want to know which harness CLIs Garuda can launch | `garuda runtime list` |
| [Install a harness](#install-a-harness) | A harness is missing or logged out | `garuda runtime inspect claude` |
| [Run a task with Claude Code, Codex, or another harness](#run-a-task-with-claude-code-codex-or-another-harness) | One task should run on a subscription harness | `garuda run --runtime claude -t "…"` |
| [Hand off a Garuda session to an external harness](#hand-off-a-garuda-session-to-an-external-harness) | A native session did the groundwork and a harness should continue | `garuda runtime handoff --session latest --to codex` |
| [Recover or take back a session](#recover-or-take-back-a-session) | A run was interrupted, or a harness finished and native should continue | `garuda runtime recover --session latest` |
| [Fork an earlier conversation context](#fork-an-earlier-conversation-context) | You want to try another approach from an earlier point of a native session | `garuda run --fork SOURCE_SESSION --fork-at 5 -t "…"` |
| [Route tasks to runtimes automatically](#route-tasks-to-runtimes-automatically) | Certain kinds of tasks should always start on one runtime | `routing:` in `~/.agent/settings.yaml` |
| [Skip a harness whose subscription limit is used up](#skip-a-harness-whose-subscription-limit-is-used-up) | A role's main harness sometimes hits its plan limit | a role `fallback` |
| [Add a cheaper model for investigation](#add-a-cheaper-model-for-investigation) | The main model spends many turns reading and searching | `collection:` in `~/.agent/settings.yaml` |
| [Use Garuda from an ACP editor](#use-garuda-from-an-acp-editor) | An ACP-capable editor should use Garuda's native agent | `python -m garuda.acp.server --workspace DIR` |
| [Debug an agent-launched Python script](#debug-an-agent-launched-python-script) | The agent should step through a failing script | `debug_launch` tools in an agent definition |
| [Benchmark and evaluate](#benchmark-and-evaluate) | You measure Garuda, not day-to-day work | `garuda run --mode eval --trajectory run.jsonl -t "…"` |
| [Run offline incident regressions](#run-offline-incident-regressions) | You want regression evidence with no provider calls | `python -m garuda.eval.contract_matrix --incidents --out incident-reports` |
| [Aggregate tool results in a confined Python cell](#aggregate-tool-results-in-a-confined-python-cell) | The agent should combine several tool results in code | `code_cell` in an agent definition |

## See which external harnesses are ready

<p class="gd-facts">Changes files: no</p>

**Use it when** you want to know which harness CLIs are installed and which
Garuda can launch.

```bash
garuda runtime list
garuda runtime inspect claude
```

**What happens**

- Garuda checks each entry in its trusted catalog (`claude`, `codex`,
  `cursor`, `opencode`, `pi`, `goose`, `omp`): is the executable installed,
  what version it is, what it can do, and setup hints.
- Add `--json` for machine-readable output.

**Watch for**

- Login and quota show as `unknown` unless the vendor reports them; Garuda
  never reads credential files to find out.

### Install a harness

You install and log in to each vendor's CLI yourself. Garuda launches it but
never reads, copies, stores, or proxies your vendor login.

=== "Claude Code"

    Install [Node.js 22+](https://nodejs.org/en/download) (including npm), then
    [Claude Code](https://code.claude.com/docs/en/setup#install-with-npm) and its adapter:

    ```bash
    npm install -g @anthropic-ai/claude-code
    claude   # first run: log in with your Claude Pro/Max account, then exit
    claude auth status
    npm install -g @agentclientprotocol/claude-agent-acp@0.110.1
    claude-agent-acp --version
    garuda runtime inspect claude
    ```

    Claude Code adapter 0.110.1 supports role options and offers Haiku 5.5
    (`haiku`) with effort levels and `auto`. Version 0.85.0 remains proven for
    role options. Consult forwarding is proven only on 0.85.0.

    Don't set `ANTHROPIC_API_KEY` if you want to use your subscription.

=== "Codex"

    Install [Node.js 22+](https://nodejs.org/en/download) (including npm), then
    the [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) and its adapter:

    ```bash
    npm install -g @openai/codex
    codex login   # sign in with ChatGPT
    codex login status
    npm install -g @agentclientprotocol/codex-acp@2.9.0
    codex-acp --version
    garuda runtime inspect codex
    ```

    Codex ACP 2.9.0 supports role options and offers `gpt-6.2-sol`. Version
    2.1.1 remains proven for role options. Codex quota-bound recovery and
    consult forwarding are proven only on 2.1.1.

=== "OpenCode, Cursor, Pi, Goose, omp"

    Install and log in to the vendor's CLI, then check it with
    `garuda runtime inspect opencode` (or `cursor`, `pi`, `goose`, `omp`).
    Each one's install commands, login and limits (for example, OpenCode
    runs only with `permissions: auto` or `yolo`, and `omp` has only had a
    no-prompt conformance check) are in
    [External harnesses → Vendor setup](../guides/external-harnesses.md#vendor-setup).

??? note "Node.js versions each package needs"

    Node 22+ is recommended for both examples. In primary npm package metadata
    checked on 2026-10-23, [Claude Code 2.1.309](https://registry.npmjs.org/%40anthropic-ai%2Fclaude-code/2.1.309)
    and the [Claude adapter 0.85.0](https://registry.npmjs.org/%40agentclientprotocol%2Fclaude-agent-acp/0.85.0)
    both declare Node 22+, as does the Claude adapter 0.110.1 used for its
    capability capture. In the Codex ACP 2.9.0 installation used for the
    capability capture, the bundled Codex CLI 0.171.0 declares Node 16+ and
    `open` 11.0.4 declares Node 20+. The adapter has no `engines.node` field.
    Newer CLI or dependency releases can raise these requirements.

Use a proven adapter version to set a role's `model_id`, `effort`, and
`harness_mode`. Garuda refuses roles that set these options on an unproven
adapter before sending a prompt (`role.options_unproven`). Omit the version pin
only if your roles leave all three unset. Run `garuda doctor --runtime claude`
(or `--runtime codex`) to check the install and login. Details and limits
for each vendor are in the
[External harnesses guide](../guides/external-harnesses.md#vendor-setup).

## Run a task with Claude Code, Codex, or another harness

<p class="gd-facts">Changes files: yes, by the harness · Runs on: your machine · Needs: the vendor CLI</p>

**Use it when** one task should run on a harness you are logged in to, with no
provider API key.

=== "Claude Code"

    ```bash
    garuda run --runtime claude -t "Add type hints to src/utils.py"
    ```

=== "Codex"

    ```bash
    garuda run --runtime codex -t "Add type hints to src/utils.py"
    ```

**What happens**

1. Garuda resolves the trusted catalog entry. An unknown, disabled, or
   missing runtime is refused.
2. It locks the workspace, records a session and the starting state, and
   launches the exact executable it found.
3. Approval requests from the harness reach you as a `y/N` prompt on an
   interactive terminal. In a headless run they are denied and recorded.
4. When the harness ends its turn, Garuda records the workspace changes and
   stops the process.

`--check`, `--no-edits`, `--name`, `--bg`, `--isolation worktree` and `@name`
briefs work the same way with a harness: with `--isolation worktree` the
harness works in the session's own Git worktree (see
[Let two tasks edit at once](parallel.md#let-two-tasks-edit-at-once)). The
workspace kinds (`--workspace-kind docker` and the others) don't apply: the
harness runs on your machine. To pin the harness's model and effort, run it as a
[role](teams.md#run-a-task-as-a-role); Garuda sets them before the first prompt
on adapter versions where that was proven, and refuses otherwise.

To verify selected criteria after a standalone harness run, supply an explicit
acceptance check:

```bash
garuda run --runtime codex -t "Fix the failing tests" --check "pytest -q"
```

The harness ending its turn and the check passing are separate outcomes.
Garuda records the check's authority, workspace fingerprint and result. This
post-run verification does not enforce the native completion gate inside the
harness or confine the harness's tools. Checked flows have separate recovery
eligibility rules; this standalone example does not enroll a flow in recovery.

**Watch for**

- **"Completed" is not "verified".** It means the harness ended its turn. Add
  `--check` for a result Garuda measures.
- **Headless runs deny approvals.** Run in an interactive terminal to answer
  the harness's requests yourself.
- **A mistyped or disabled runtime is refused** before anything starts.
- **A failed start can move to the native harness.** If an installed harness
  fails to **start** and the workspace is unchanged, Garuda moves the session
  once to `fallback_runtime` (native by default) and records why in the
  session. The native run then uses your model API key.

## Hand off a Garuda session to an external harness

<p class="gd-facts">Changes: session ownership · Preview first, then confirm · Source: a native session (needs a provider API key)</p>

**Use it when** a native session has done the groundwork and you want a
harness to continue it.

```bash
garuda runtime handoff --session latest --to codex
garuda runtime handoff --session latest --to codex --confirm
```

**What happens**

The first command only previews. The second runs a one-shot transaction:

```mermaid
sequenceDiagram
  participant You
  participant Garuda
  participant Native as Native session
  participant Target as External harness
  You->>Garuda: handoff --confirm
  Garuda->>Native: pause and checkpoint, capture workspace changes
  Garuda->>Target: start the exact executable found in the preview check
  Target-->>Garuda: acknowledge
  Note over Garuda,Target: Failure before this point rolls back to native.<br/>After it, the session belongs to the target.
  Garuda->>Native: close
  Garuda->>Target: send the handoff package as the first prompt
  Target-->>Garuda: turn ends
  Garuda->>Target: close and retire the process
```

The handoff package holds bounded task state, evidence references, and the
workspace changes. It never contains vendor credentials, raw secrets, or the
full transcript. Add `--workspace DIR` if the session recorded a relative
path and you're running from somewhere else.

**Watch for**

- A refused handoff exits `2` with the reason on stderr, and the preview
  refuses the same targets `--confirm` does, so a script can tell a refused
  handoff from one that happened. The refusal codes are listed in
  [Hand off a native session](../features/routing-and-handoff.md#hand-off-a-native-session).
- The source must be a native session. A session an external runtime already
  owns refuses with `runtime.handoff_external_source`.
- After the target acknowledges, the session belongs to it. To get it back,
  see [Recover or take back a session](#recover-or-take-back-a-session).

Generated context carries redacted evidence: a check such as
`DB_PASSWORD=example-value pytest tests/test_login.py` appears as
`[REDACTED:credential] pytest tests/test_login.py` in `current-task.md` and
`handoff.md`. Failure summaries receive the same treatment, including
`AWS_SECRET_ACCESS_KEY`/`HF_TOKEN` assignments and standalone `hf_`/`sk-ant-`
tokens. An unquoted value is redacted whole, including `=`, `,` or `;` inside
it (`DB_PASSWORD=FAKE7=Qr9t`), a `password:` value up to the end of its line,
and the password in `curl -u user:password` (the user name stays). A redaction
note records the transformation. Unknown secret formats can
still escape pattern matching; keep credentials out of commands and evidence.

## Recover or take back a session

<p class="gd-facts">Changes: session ownership only</p>

**Use it when** a run was interrupted, or a harness finished and you want
Garuda's native harness to continue.

```mermaid
stateDiagram-v2
  [*] --> Native
  Native --> External: handoff --confirm
  External --> Native: runtime reclaim, once the target is proven stopped
  Native --> Native: runtime resume or run --resume
```

```bash
garuda runtime recover --session latest
garuda runtime reclaim --session latest
garuda runtime resume --session latest -t "Continue after the external run"
```

**What happens**

- `recover` classifies the session as `resumable`, `rolled_back`, or
  `external` (owned by a harness that may still be acting). After a crash it
  also releases the workspace lease and capacity slots that the dead run
  still held, once it proves that no process the run started is still alive.
- `reclaim` returns an `external` session to native. It refuses while a
  workspace lock, a live recorded process, or an active target state says the
  harness might still be running. It repairs ownership; it does not undo the
  harness's changes.
- `resume` continues a native session with a new task.

**Continue on a different runtime.** `--resume` with `--as` starts a new,
linked session on another runtime, seeded with the old session's brief (its
task, state, changed files, checks and final answer, never the transcript):

```bash
garuda run --resume latest --as claude -t "Finish the remaining TODOs"
```

```text title="What you should see"
[garuda] resuming 7f17ef21 on claude through a brief (continued on another runtime)
```

**Watch for**

- `--as` without `--resume` refuses (`session.as_needs_resume`). With `--as`,
  your `defaults.role` is not applied; an explicit `--role` must name a role on
  that same harness, or the run refuses with `config.conflict` (also when the
  role's fallback chain would start another harness instead).
- Resuming a session that an external harness ran uses the harness's own
  session reload only on adapter versions where that was proven; otherwise it
  also starts a linked session from the brief.
- A session whose owner is still running refuses.
- `reclaim` repairs ownership only. It does not undo the harness's changes.

Need help from someone else? The default command prints a redacted diagnostic
bundle with a versioned failure projection:

```bash
garuda runtime support --session latest
garuda runtime support --session latest \
  --select causes,identities,review,acceptance --preview
# Review the exact JSON and copy its digest, then capture only if wanted:
garuda runtime support --session latest \
  --select causes,identities,review,acceptance \
  --capture --confirm-digest DIGEST_FROM_PREVIEW
garuda runtime support --session latest \
  --select causes,identities,review,acceptance --export > diagnostic.json
```

??? note "What a support bundle reads, keeps and leaves out"

    Preview and export only read the selected session. They do not probe a
    provider, inspect credentials, run Git, replay work, repair records or prune
    snapshots. Capture revalidates the preview digest and publishes an owner-private
    snapshot. A session keeps at most eight snapshots and 2 MiB for seven days.
    Capture removes abandoned private staging files under its lock and refuses a
    directory with more than 64 entries or unsupported files. Inspection reports a
    sparse recorded failure separately from an unavailable explanation.
    Raw transcripts, reasoning, tool arguments, protocol frames and vendor auth are
    outside the schema. Older sessions can therefore show `unavailable`; Garuda
    does not infer a cause from event counts or a later quota refusal.

## Fork an earlier conversation context

<p class="gd-facts">Source: a terminal native session · Needs: a provider API key to run the fork</p>

**Use it when** you want to try another approach from an earlier point in a
saved native conversation. When you only need findings, use a
[collection brief](#add-a-cheaper-model-for-investigation) or a named
session's brief instead.

```bash
garuda sessions fork-preview SOURCE_SESSION --at 5 --json
garuda run --fork SOURCE_SESSION --fork-at 5 -t "Try the other approach"
garuda sessions show latest --json
# Select the newest source across projects for both preview and execution:
garuda sessions fork-preview latest --at 5 --all-projects --json
garuda run --fork latest --fork-at 5 --all-projects -t "Try the other approach"
```

**What happens**

- `fork-preview` only reads. It starts no model and changes no files.
- `run --fork` starts a new session from messages 0 through the index you
  give. It rewinds the **conversation context only**: files and processes are
  not restored, and your current workspace is used.

**Watch for**

- Earlier check results and candidate claims are stale in the fork; the fork
  must verify its current work.
- A fork refuses ACP sources, live sources, `--resume`, `--as`, `--bg`, and
  worktree creation.
- A successful preview does not promise the run is admitted; the run
  revalidates its source.

The detail behind those points:

Preview validates the same terminal native source and complete tool-batch prefix
as execution. It reports source digests, historical receipt references and stale
evidence without revealing transcript text. Both text and JSON show the
requested/effective indices, adjustment reason when a tool batch is incomplete,
and retained message count. It reads only: no model, environment, session, lease or capacity reservation
is created, and files/processes are unchanged. Admission and artifact inheritance
are explicitly **not checked**. Preview does not build resumed context or inherit
artifacts; those steps can still refuse a source after ordinary admission, even
when preview succeeds. A later run must also revalidate its source.

??? note "How a source session is selected, and the preview's read limits"

    Project-scoped names, prefixes and `latest` require the store's existing project identity key.
    Preview refuses a missing or malformed key without creating locks or repairing
    identity. A full session ID can still select its explicit source without that
    key. `--all-projects` uses the same selection as `run --fork`: `latest` selects
    the newest session anywhere and prefixes search across projects. Name markers
    must be regular files of at most 256 bytes; symlinks, special files and oversized
    markers refuse for both preview and resume, even when the name also matches an
    ID prefix. Missing markers still allow prefix lookup. Invalid saved handoffs,
    runtime segments or message shapes produce a clean refusal (exit 2) rather than a traceback.

    Preview shares an 8 MiB source-read allowance across metadata selection, checkpoint
    preparation and the final source recheck, including oversize detection. Exhaustion
    refuses with exit 2; it never validates a partial source. `latest` also refuses
    non-string saved timestamps rather than guessing an order. Missing legacy
    timestamps retain their existing empty-string ordering. Native fork execution
    keeps its full-checkpoint read policy and can accept sources too large to preview.
    Session-store size also counts against the bounded read budget for `latest` and
    prefix selection: metadata read while searching other sessions shares that
    allowance, so a large store can exhaust it even when the selected checkpoint is small.

`--fork-at` is an inclusive, zero-based index in the source session's
`messages.json` checkpoint, including system and tool messages. Index 5 retains
messages 0 through 5. It addresses the saved checkpoint, which may already be
compacted; it is not an index into the append-only event log. If the point cuts a
tool batch, Garuda backs up before that batch and records the requested and
effective indices (`-1` means the entire prefix was an incomplete batch).

The new session records `forked_from`, source-file SHA-256 digests and
`source_digest`, plus **context rewind only**: filesystem and processes were
not restored. Your current workspace is used with ordinary lease and capacity
admission and a fresh baseline. Earlier check results and candidate claims are
stale; the fork must verify its current work. Compaction keeps inherited
history in a separate marked summary that the completion judge excludes. Forking
again names the immediate source session and keeps earlier sources and the
summary's compaction marker, so the judge reports the full inherited lineage.
Archive pointers warn when the captured history includes inherited messages; retrieving
that text is a fresh observation of historical content. Constraints survive in the
working state; source events, state and receipt locations remain historical references.
The completion judge excludes fork-inherited messages from its evidence, including historical tool results, even after resuming the fork.
Missing artifacts retain unavailable/unknown status instead of becoming evidence.
`garuda sessions show` reads lineage without starting work.

This slice accepts terminal native sessions without pending ownership or
quarantine. It refuses ACP sources, live sources, `--resume`, `--as`, `--bg`, and
worktree creation with a fork. To fork context from a worktree session, select
its current directory explicitly with `--workspace`; no old worktree is restored.
Session names, prefixes and `latest` use the same project selection as resume.

The SDK uses the same runner and admission path:

```python
from garuda.sdk import SoftwareAgent

result = await SoftwareAgent(workspace=".").run(
    "Try the other approach", fork="SOURCE_SESSION", fork_at=5,
)
```

## Route tasks to runtimes automatically

<p class="gd-facts">Configured in: <code>~/.agent/settings.yaml</code> (trusted, global)</p>

**Use it when** certain kinds of tasks should always start on a particular
runtime.

```yaml title="~/.agent/settings.yaml"
routing:
  default_runtime: native
  rules:
    - id: readonly-review
      priority: 100
      runtime: codex
      when:
        agents: [reviewer]
        modes: [readonly]
```

**What happens**

Garuda picks the starting runtime from the first source that applies:

```mermaid
flowchart LR
  a["--runtime ID"] --> b["Trusted global rule"] --> c["Project rule<br/>(only if globally trusted)"] --> d["Optional classifier"] --> e["default_runtime"] --> f["native"]
```

- With the rule above, a run with the `reviewer` agent in `readonly` mode
  starts on Codex. A task that no rule matches starts on `default_runtime`.
- Every condition in a rule must match; higher `priority` wins.
- An optional classifier model can pick between approved candidates when no
  rule matches. Its answer is re-checked, and on any doubt the default is used.

**Watch for**

- Naming a runtime with `--runtime` pins it, including `--runtime native`; omit
  the flag to let rules pick another runtime.
- A project's rule applies only if you trusted it globally.

See
[Choose the starting runtime](../features/routing-and-handoff.md#choose-the-starting-runtime).

## Skip a harness whose subscription limit is used up

<p class="gd-facts">Needs: a role with a <code>fallback</code> · Reads: only documented status sources</p>

**Use it when** a role's main harness sometimes hits its plan limit and you'd
rather start on the fallback than fail.

```yaml title="~/.agent/garuda.yaml"
roles:
  coder: {harness: codex, model_id: MODEL_ID, effort: high,
          fallback: [{harness: claude, model_id: sonnet}]}
```

**What happens**

Open the dashboard's **Providers** page and press **Refresh**, or let a run
read it. Garuda skips a harness as `harness.limit_reached` only when all of
these hold at the moment it picks one:

- the limit source is proven for that exact CLI version (today: Codex's
  app-server rate-limit read; Claude Code has no documented non-interactive
  source, so it always reads *unknown*);
- the reading names the account you're logged in with now, and is at most a
  minute old;
- it says the limit is reached, with a reset time that hasn't passed.

**Watch for**

- Anything else leaves the harness eligible: an unknown limit never blocks a
  harness.
- This happens once, before the first prompt. Garuda never falls back after a
  prompt was sent.
- Claude Code always reads *unknown*, so a Claude Code role is never skipped
  this way. In a flow, a Claude limit stops the step with `flow.quota_wait`;
  see [Continue quota-stopped flows](automate.md#continue-quota-stopped-codex-and-claude-flows).

See
[External harnesses → usage and limit sources](../guides/external-harnesses.md#usage-and-limit-sources).

## Add a cheaper model for investigation

<p class="gd-facts">Configured in: <code>~/.agent/settings.yaml</code> · Off by default · Native harness: needs a provider API key</p>

**Use it when** the main model spends many turns reading and searching, and a
faster model could gather evidence in parallel.

```yaml title="~/.agent/settings.yaml"
models:
  strong:
    model: openrouter/example/reasoning
  fast-reader:
    model: openrouter/example/fast-reader
model_bindings:
  default:
    reasoning: strong
    collection: fast-reader
model_bindings_default: default
collection:
  enabled: true
  profile: explore
  handoff: brief
```

**What happens**

- Settings in a profile or project can also turn collection on, and a
  collection model must be bound.
- The main model stays in control and must explicitly call
  `delegate_collection`. Collection jobs are bounded and read-only; they can't
  edit files or finish the task.
- Each job's full trace is saved under the parent session's `subagents/`
  folder.
- `--no-collection` turns the role off for one run.

Budgets and evidence rules: [A cheaper model for investigation](../harness/subagents.md#a-cheaper-model-for-investigation).

**Watch for**

When `--max-run-tokens` or `--max-run-cost-usd` is selected, collection calls and
their reasoning-model fallbacks also consume that root budget. Collection's own
job limits still apply. An exhausted root refuses the next worker model call
before dispatch. Dollar limits stop subsequent calls based on reported spend;
they are not prepaid maxima.

## Use Garuda from an ACP editor

<p class="gd-facts">Garuda acts as the agent side of an ACP session over stdio · Native harness: needs a provider API key</p>

**Use it when** an ACP-capable editor should use Garuda's native agent.

```bash
python -m garuda.acp.server --workspace /path/to/workspace
```

Point an ACP-capable editor at this command to use Garuda's native agent from
the editor. A prompt can contain multiple text and `resource_link` blocks, the
ACP baseline every agent accepts. Garuda delivers the blocks in order, renders
each resource link as one line holding its name and URI, and does not read the
linked resource. It refuses a prompt whose resource link name or URI contains a
control character or line break before starting a turn, and neutralises `<` and
`>` (`‹`/`›` in the name, `%3C`/`%3E` in the URI) so they cannot break the
`<uri>` framing. It advertises no image, audio, or embedded-context prompt
capability, so it also refuses a prompt containing those blocks before starting
a turn.

A turn that ends unsuccessfully, for example because the model call failed,
is not reported as `end_turn`: the editor receives an `error` session update
with the bounded reason and a JSON-RPC error for `session/prompt`. A cancelled
turn still ends with `stopReason: cancelled`.

??? note "Transport limits and exit codes"

    The stdio transport buffers split writes and frames larger than 64 KiB until
    their newline arrives, with a 16 MiB limit per frame. Blank lines are ignored.
    Malformed or oversized frames, and an unfinished record at EOF, end the server
    with exit code 2. Launching this module leaves stderr free of `runpy` warnings.
    At EOF, queued replies drain before writer shutdown; a failed or timed-out drain
    returns a nonzero exit code.

## Debug an agent-launched Python script

<p class="gd-facts">Native harness: needs a provider API key · Workspace: local only</p>

**Use it when** the agent should set a breakpoint in a failing Python script
and step through it.

Install `debugpy==1.8.19` into the Python environment running Garuda. Save this
explicitly selected definition as `.agent/agents/debug-python.yaml`:

```yaml title=".agent/agents/debug-python.yaml"
version: 1
extends: garuda/build
tools:
  add: [debug_launch, debug_inspect, debug_variables, debug_control]
  options:
    debug_launch:
      max_variables: 30
      max_depth: 2
      max_chars: 8000
      output_chars: 10000
```

```bash
garuda run --agent-file .agent/agents/debug-python.yaml --workspace-kind local --permission-mode smart \
  -t "Launch demo.py with a breakpoint at line 10. Inspect its stack and local variables, step into the failing function, then disconnect. Run pytest independently to check the fix."
```

**What happens**

The agent calls `debug_launch` with `program: demo.py` and `breakpoints: [10]`.
It uses the returned `debug_session_id` for `debug_inspect` operations
`stackTrace`, `scopes`, `output` and `status`; `debug_variables` accepts
`operation: variables`. Frame and variable `handle` values come from the
preceding inspection. `debug_control` supports
`next`, `stepIn`, `stepOut`, `continue`, `disconnect` and `terminate`. Handles
expire when execution resumes. Without breakpoints, launch stops on entry.

Adapter replies and stop waits are bounded to 15 seconds. A timeout reports an
error and retains owned sessions; a launch that is still running includes its
`debug_session_id` in the error. Use `status` to observe a later stop or
`disconnect` to close it. An unanswered request leaves state `unknown` until a
later adapter event establishes it. Run cancellation or the run deadline reaps
all debug sessions owned by that agent session.

**Watch for**

The tools are absent by default, including from `all` and `read-only` presets.
Launch runs code and uses bash permission rules; readonly denies launch,
execution control and variable rendering. Only agent-launched files physically
inside a local workspace are accepted. Docker, remote, sandbox and tmux
workspaces refuse debugging; their ordinary tools keep their existing requirements.

??? note "Hard caps, unsupported requests and cleanup"

    Hard caps are 100 breakpoints, 32 stack frames, 100 variables across a recursive
    inspection, depth 3, 12,000 stack/scope/variable response characters and 20,000
    captured output characters. Options lower these limits; `max_chars` has a
    minimum of 1024 for the evidence envelope. Output is a bounded tail with a
    truncation flag. Adapter capabilities are reported separately from Garuda's
    supported subset.

    Attach, evaluate, explicit getters, arbitrary object expansion, setVariable,
    memory and raw DAP requests are unsupported. Debugpy may call user `repr` methods
    while rendering variable summaries, which require mutating authority. The
    service is a debugging guardrail, not confinement. Disconnect and teardown kill
    and verify the issued POSIX session,
    including the debuggee's process group. Unavailable process-table evidence or
    unsettled processes report **cleanup unproved** and retain quarantine; daemons
    that leave the session are outside this ownership proof. Process-table access
    and local sockets must be available. Debugger observations do not establish
    that a fix passes independent acceptance checks.

## Benchmark and evaluate

<p class="gd-facts">For: measuring Garuda, not day-to-day work · Native harness: needs a provider API key</p>

**Use it when** you measure how well Garuda completes a task, not for
day-to-day work.

```bash
garuda run --mode eval --trajectory run.jsonl -t "Make the failing tests pass"
```

`--mode eval` applies the benchmark-grade completion checks, and
`--trajectory` saves the run's events for analysis. For benchmark setups and
paired dual-model reports (`garuda eval dual-model report ...`), see
[Evaluation](../evaluation/index.md).

## Run offline incident regressions

<p class="gd-facts">No provider calls or credentials · Runs: scripted model responses</p>

**Use it when** you want regression evidence from a source checkout without
calling a provider.

```bash
python -m garuda.eval.contract_matrix --incidents --out incident-reports
```

This opt-in corpus creates temporary synthetic Git repositories and runs
ScriptModel responses without provider calls or credentials. Inspect
`incident-reports/incidents-v1.json` for separate model completion, authorized
acceptance, coverage and unknown cost. Its contracts currently pass, except partial
tool arguments, which are explicitly expected-fail because a well-formed prefix on
a length-truncated response can execute. Exit zero means the corpus recorded
its expected outcomes, including that gap. It does not mean every guard exists.
See [Evaluation](../evaluation/index.md#offline-incident-evidence) for scope and
controlled comparisons.

## Aggregate tool results in a confined Python cell

<p class="gd-facts">Native harness: needs a provider API key · Workspace: Docker, remote Docker or Linux sandbox</p>

**Use it when** the agent should combine several tool results in a few lines
of Python instead of one model turn per result.

Add `code_cell` explicitly to an agent definition; it is absent from default
and `all` tool selections. The cell is mutating and cannot run in read-only mode.

```yaml title=".agent/agents/cell-investigator.yaml"
version: 1
name: cell-investigator
extends: garuda/build
tools:
  add: [code_cell]
  options:
    code_cell:
      timeout: 10
      output_bytes: 32768
      nested_calls: 8
```

Save this as `.agent/agents/cell-investigator.yaml`. With Docker available,
preinstall `python:3.12-slim` on the selected daemon yourself (for example,
`docker pull python:3.12-slim`), then run:

```bash
garuda run --agent cell-investigator --workspace-kind docker -t "Use a code cell to count lines in README.md and return only the count."
```

The model can call `code_cell` with this code:

```python
reply = tool("read_file", {"path": "README.md"})
if reply["is_error"]:
    raise RuntimeError(reply["content"])
result = {"lines": len(reply["content"].splitlines())}
```

`inputs` is an optional JSON object. Assign a JSON-serializable `result`; printed
text is also returned. The scratch worker has no workspace mount or network.
Every `tool` request is screened and recorded by the ordinary host ToolRunner;
a denied write stays denied. Intermediate replies stay inside the cell, while
session events retain nested receipts with cell id and request index.

**Watch for**

Defaults are 10 seconds, 32 KiB output, eight nested requests, and 32 KiB combined
code/input. Options may set positive values up to 30 seconds, 64 KiB output and
32 requests; run deadlines may shorten execution. The timeout counts the cell's own
launch and code, not time spent inside nested `tool` calls: a nested `bash` call
waiting for your approval, or running its own longer timeout, does not use up the
cell's budget. Bridge frames/replies are also
bounded at 64 KiB. Cancellation, time/output/request limits and worker death
terminate the cell; interrupted effects remain unknown and are never replayed
automatically. Container/process cleanup can take additional bounded time.

Linux `--workspace-kind sandbox` supports cells only when bubblewrap can launch
and Garuda's Python resides in its mounted system runtime paths. macOS Seatbelt,
local, tmux and environments without this capability explicitly refuse. Docker
and remote Docker use a separate preinstalled cell image, so the workspace's own
image does not need Python. Cells cannot invoke another code cell.

## Next steps

<div class="grid cards" markdown>

-   :material-sitemap-outline: **Workflows**

    ---

    Put harnesses on roles and chain them into flows.

    [:octicons-arrow-right-24: Open Workflows](../workflows/index.md)

-   :material-connection: **External harnesses**

    ---

    Vendor setup, modes and limits for each harness.

    [:octicons-arrow-right-24: Read the guide](../guides/external-harnesses.md)

-   :material-swap-horizontal: **Routing and handoff**

    ---

    Rules, limit skips and moving a session between runtimes.

    [:octicons-arrow-right-24: Read](../features/routing-and-handoff.md)

-   :material-book-open-variant: **CLI reference**

    ---

    Every command and flag.

    [:octicons-arrow-right-24: Reference](../reference/cli.md)

</div>
