# CLI reference

Every public `garuda` command with its flags, defaults, exit codes and one real example.

`--help` on any command (for example `garuda flow run --help`) prints the same
flags for your installed version. Task-shaped recipes are in the
[Cheat sheet](cheat-sheet.md); error codes are explained in
[Troubleshooting](troubleshooting.md#error-and-stop-codes); `garuda.yaml` keys
are in the [Configuration reference](configuration.md).

## Commands at a glance

| Group | Commands | Use it to |
|---|---|---|
| [Run tasks](#run-tasks) | [`run`](#garuda-run), [`chat`](#garuda-chat), [`recipe run`](#garuda-recipe-run) | Run one agent: headless, interactive, or a multi-step recipe |
| [Starters](#starters) | [`starter list`](#garuda-starter-list), [`show`](#garuda-starter-show), [`run`](#garuda-starter-run), [`result`](#garuda-starter-result), [`example`](#garuda-starter-example) | Preview and start a packaged journey without writing a flow |
| [Sessions](#sessions) | [`sessions`](#garuda-sessions), [`show`](#garuda-sessions-show), [`cancel`](#garuda-sessions-cancel), [`merge`](#garuda-sessions-merge), [`remove-worktree`](#garuda-sessions-remove-worktree), [`fork-preview`](#garuda-sessions-fork-preview), [`cleanup-workers`](#garuda-sessions-cleanup-workers), [`discard-worker`](#garuda-sessions-discard-worker) | List, inspect, stop and merge recorded runs |
| [Approvals](#garuda-approvals-list) | [`approvals list`](#garuda-approvals-list), [`answer`](#garuda-approvals-answer) | Answer a permission request that is waiting: a `garuda chat`, an ACP server session, or a run queued from the dashboard |
| [Flows](#flows) | [`flow list`](#garuda-flow-list), [`run`](#garuda-flow-run), [`show`](#garuda-flow-show), [`export`](#garuda-flow-export), [`resume`](#garuda-flow-resume), [`signoff`](#garuda-flow-signoff), [`rollback`](#garuda-flow-rollback), [`publish`](#garuda-flow-publish), [`follow`](#garuda-flow-follow), [`notify test`](#garuda-notify-test) | Run a workflow of several roles, watch it, resume it, publish it |
| [Quota recovery](#quota-recovery) | [`recovery enable`](#garuda-recovery-enable), [`disable`](#garuda-recovery-disable), [`status`](#garuda-recovery-status), [`tick`](#garuda-recovery-tick), [`cancel`](#garuda-recovery-cancel) | Continue a flow after a usage limit resets |
| [Triggers](#triggers) | [`triggers enable`](#garuda-triggers-enable), [`disable`](#garuda-triggers-disable), [`list`](#garuda-triggers-list), [`test`](#garuda-triggers-test), [`run`](#garuda-triggers-run), [`history`](#garuda-triggers-history), [`pause`](#garuda-triggers-pause), [`resume`](#garuda-triggers-resume), [`tick`](#garuda-triggers-tick) | Start a flow by itself on a schedule |
| [Configuration and setup](#configuration-and-setup) | [`init`](#garuda-init), [`doctor`](#garuda-doctor), [`config show`](#garuda-config-show), [`check`](#garuda-config-check), [`trust`](#garuda-config-trust), [`migrate`](#garuda-config-migrate), [`mcp list`](#garuda-mcp-list), [`mcp trust`](#garuda-mcp-trust), [`lsp list`](#garuda-lsp-list) | Create, check and trust your configuration |
| [Agents and memory](#agents-and-memory) | [`agent list`](#garuda-agent-list), [`show`](#garuda-agent-show), [`prompt`](#garuda-agent-prompt), [`check`](#garuda-agent-check), [`new`](#garuda-agent-new), [`migrate`](#garuda-agent-migrate), [`memory list`](#garuda-memory-list), [`review`](#garuda-memory-review), [`search`](#garuda-memory-search) | Define native agents and review remembered notes |
| [Interfaces](#interfaces) | [`web`](#garuda-web), [`serve`](#garuda-serve) | Open the dashboard or the JSON-RPC job service |
| [Runtimes](#runtimes) | [`runtime list`](#garuda-runtime-list), [`inspect`](#garuda-runtime-inspect), [`handoff`](#garuda-runtime-handoff), [`resume`](#garuda-runtime-resume), [`recover`](#garuda-runtime-recover), [`reclaim`](#garuda-runtime-reclaim), [`install`](#garuda-runtime-install), [`support`](#garuda-runtime-support) | Inspect harnesses, recover a session, collect a support bundle |
| [Evaluation](#evaluation) | [`eval dual-model report`](#garuda-eval-dual-model-report) | Build an offline paired-trial report |

The first command to try, on each harness:

=== "Native harness"

    One agent on Garuda's own loop. Needs a provider API key or a local model.

    ```bash
    garuda run -t "Add a /health endpoint that returns 200" --check "pytest -q"
    ```

=== "Claude Code"

    One agent on your Claude Code subscription, over ACP. No API key.

    ```bash
    garuda run --runtime claude -t "Add a /health endpoint that returns 200"
    ```

=== "Codex"

    One agent on your Codex subscription, over ACP. No API key.

    ```bash
    garuda run --runtime codex -t "Add a /health endpoint that returns 200"
    ```

A workflow of several roles is `garuda flow run plan-build-review -t "Add a /health endpoint"`;
see [Flows](#flows).

Top-level usage lists public commands only. The internal worker and consult
entry points (`__worker`, `_consult-mcp`) are callable by Garuda's own
subprocesses and are not documented here. `tests/test_docs_reference.py` fails
when a public command or flag is missing from this page.

`garuda --version` prints the installed version, plus the git commit when Garuda
runs from a checkout.

!!! note "Native harness or external harness"

    Commands that run Garuda's own model loop (`garuda run` without a role or
    `--runtime`, `garuda chat`, `garuda serve`, `garuda recipe run`,
    `garuda runtime resume`, and dashboard conversations on a native model) need
    a provider API key. A Claude Code or Codex subscription is not one: those
    run through a `garuda.yaml` role or `--runtime` on an external harness over ACP. See the
    [feature index](features.md#native-loop-or-external-harness).

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | The work ran and failed, or a check command (`doctor`, `config check`, `agent check`) found an error. |
| `2` | Usage error (argparse) or a typed refusal before any work started: `Error: CODE: message` on stderr. A command group named without its subcommand (for example `garuda flow` or `garuda eval`) prints that group's help on stderr and exits 2; bare `garuda sessions` is a command of its own and lists sessions. |
| `3` | The work finished but its result is held back or needs attention: a stopped flow, a `--no-edits` run that changed the workspace, a `recovery tick` with a blocked flow, or failed release gates with `--require-passing-gates`. |
| `130`, `143` | Interrupted by SIGINT (Ctrl-C) or SIGTERM; the session is settled `cancelled` (flows `interrupted`). |

## Session references

Session arguments (`--resume`, `--fork`, `--session`, and the `S`, `FLOW` and
`SESSION` positionals) accept a full ID, a unique prefix from
`garuda sessions`, a session name, or `latest`. Names, prefixes and `latest`
are looked up in the current project (or `--workspace`); `--all-projects`,
where offered, searches every project. A full ID always resolves.
`garuda runtime` subcommands take an ID, a unique prefix or `latest`, not a
name.

## Run tasks

### `garuda run`

Run one headless task. Without `--role` or `--runtime` the task runs on the
native harness (API key needed). With `--role NAME` it runs as that `garuda.yaml`
role (its harness, exact model, effort and permission ceiling); with
`--runtime ID` on a trusted runtime such as `claude` or `codex`.

```bash
garuda run --role coder -t "Add a --verbose flag to cli.py" --check "pytest -q"
garuda run --runtime claude --isolation worktree -t "Fix the flaky retry test" --name retry-fix
garuda run --resume retry-fix --as codex -t "Review what the last session changed"
```

=== "Task and model"

    | Flag | Use |
    |---|---|
    | `-t, --task TEXT` | Task text. An empty or whitespace-only task refuses with `task.missing` (exit 1) |
    | `-f, --file PATH` | Read the task from a file (`task.file_unreadable` if it cannot be read) |
    | `--resume SESSION` | Continue a saved session. A native session continues from its transcript; an ACP session through the harness's own reload where proven for the adapter version, otherwise through a new linked session started from its brief. A session whose owner is still running refuses with `session.live_owner` |
    | `--as RUNTIME` | With `--resume`, continue on another runtime: a new linked session started from the resumed session's brief. Without `--resume` it refuses with `session.as_needs_resume`. It does not apply `defaults.role`; pass `--role` for a role whose harness is that runtime (a role on another harness refuses with `config.conflict`) |
    | `--fork SESSION` | Fork a saved native session's context into a new session (context only: no files or processes are restored). ACP and flow sessions refuse with `fork.source_not_native`; a `--role` on a non-native harness refuses with `fork.role_not_native` |
    | `--fork-at INDEX` | With `--fork`, keep messages through this zero-based index (inclusive); complete tool batches only. See [example](../use-cases/advanced.md#fork-an-earlier-conversation-context) |
    | `--all-projects` | With `--resume latest` or `--fork latest`, take the newest session from any project |
    | `--name NAME` | Name the session (unique in the project, else `session.name_taken`); defaults to a slug of the task |
    | `--with NAME` | Attach the brief of a session in this project (repeatable); `@name` in the task does the same |
    | `--with-id FULL_ID` | Attach a session's brief by full id (repeatable); another project's needs `--allow-cross-project-context` or a yes when asked |
    | `--allow-cross-project-context` | Grant `--with-id` sessions from other projects without asking (headless) |
    | `--role NAME` | Run as a `garuda.yaml` role: its harness, exact model, effort and permissions |
    | `--harness-mode MODE` | Run the selected external role in this mode of its harness for this run (Claude Code `acceptEdits`, Codex `read-only`, …); it must fit the role's permissions (`role.mode_exceeds_permissions`) and needs a role (`role.mode_needs_role`) |
    | `--model MODEL` | Reasoning model, `provider/model` (alias of `--reasoning-model`; explicit beats environment and bindings). Native harness |
    | `--reasoning-model MODEL` | The reasoning model: owns the controller loop and all mutations. Native harness |
    | `--collection-model MODEL` | Optional collection model for bounded read-only investigation jobs (needs collection enabled in trusted settings). Native harness |
    | `--no-collection` | Turn the collection role off for this run |
    | `--reasoning-effort LEVEL` | `minimal`, `low`, `medium` or `high` extended thinking (cross-provider). Native harness |
    | `--thinking-budget TOKENS` | Anthropic extended-thinking budget in tokens (enables thinking). Native harness |

=== "Workspace"

    | Flag | Use |
    |---|---|
    | `--workspace DIR` | Workspace root (default: current directory). A missing path refuses with `workspace.missing`, a file with `workspace.not_directory` (exit 2) |
    | `--isolation MODE` | `shared` (default, unless garuda.yaml `sessions.isolation` sets another): edit the workspace; `worktree`: a linked Git worktree on branch `garuda/<session>` (merge it with `garuda sessions merge`); `auto`: a worktree only while another session edits. Uncommitted source changes are not carried over. Not confinement |
    | `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker`, `remote` or `container`. ACP roles require `local`; the other kinds are for the native harness |
    | `--container NAME_OR_ID` | With `--workspace-kind container` (required there, refused otherwise): the running container every native tool acts in. Garuda never creates, stops or removes it ([use case](../use-cases/change-code.md#work-inside-a-container-that-is-already-running)) |
    | `--container-workdir PATH` | Absolute working directory inside `--container` (default: the image's `WORKDIR`, else `/`) |
    | `--docker-image IMAGE` | Container image for `docker` and `remote` (default `ubuntu:22.04`) |
    | `--docker-host HOST` | Remote Docker daemon host (`DOCKER_HOST`); also used by `container` |
    | `--docker-memory SIZE` | Container memory limit (default `2g`) |
    | `--docker-cpus N` | Container CPU limit (default `2`) |
    | `--no-network` | Disable container networking for `docker` and `remote` (default: bridged) |
    | `--allow-network` | Allow network inside the `sandbox` kind (default: denied) |
    | `--allow-unsandboxed` | Run the `sandbox` kind unconfined when no OS sandbox backend exists (default: refuse). It does not create an isolation boundary |

=== "Agent and permissions"

    | Flag | Use |
    |---|---|
    | `--agent NAME` | Agent definition, such as `build` (native default), `plan`, `explore`, `reviewer`, `harbor`, or your own. For an ACP role, the [role agent projection](../workflows/roles.md#a-roles-agent) applies |
    | `--agent-file PATH` | Run a definition file instead of a named agent; selects a source and grants no trust (a file inside the workspace is project content) |
    | `--agents-dir DIR` | Profiles directory to use instead of `.agent/agents` and `.garuda/agents` (built-ins still apply) |
    | `--runtime ID` | A trusted runtime id or project alias. Naming one, including `native`, pins it; omitted, routing rules may choose (native is the default) |
    | `--mode MODE` | Run posture: `interactive` (default), `readonly`, `eval` or `rigorous` (`standard` = `interactive`). The completion gates are native harness features: `eval` and `rigorous` on an ACP runtime refuse with `run.options_unsupported` |
    | `--permission-mode MODE` | `smart`, `readonly`, `auto` or `yolo`; overrides the mode and profile. With a role, it can only lower the role's `permissions` |
    | `--no-edits` | Run with read-only permissions and compare the workspace afterwards; if it changed, output is withheld (exit 3). ACP runs require Docker confinement (`workspace.readonly_unenforced` otherwise) |
    | `--check COMMAND` | An acceptance check to run after the session (repeatable); its result is the session's verification |
    | `--mcp-config PATH` | Explicit MCP config (skips discovery of `.agent/mcp.*`, `.garuda/mcp.*`); a malformed entry refuses with `mcp.config_invalid`. Native runs only: an ACP run refuses it |
    | `--load-project-tools` | Import `.agent/tools/*.py` (runs repository code; overrides the `load_project_tools` setting) |

=== "Limits and output"

    | Flag | Use |
    |---|---|
    | `--max-turns N` | Agent turn limit. Native harness; refused on an ACP runtime (`run.acp_limit_unenforceable`) |
    | `--deadline-sec N` | Wall-clock budget. Native: the agent paces itself and reserves turns to finish. ACP: the turn is cancelled when it runs out and the session fails with `run.deadline_exceeded` |
    | `--max-run-tokens N` | Token budget (N ≥ 1) shared by the whole native run tree; calls reserve before sending. Refused on an ACP runtime |
    | `--max-run-cost-usd X` | Stop admitting model calls once reported spend reaches X (finite, > 0); unreported cost stops admission unless `--max-run-tokens` is set. Refused on an ACP runtime |
    | `--bg` | Queue the run and return at once, printing the session id; a detached worker waits for its turn without a workspace lease, runs it, and releases its slot. ACP limits that cannot be enforced are refused at admission; a worker whose classifier picks an ACP runtime settles `refused` with `background_refusal: run.acp_limit_unenforceable` |
    | `--json` | Print JSONL events to stdout, each with its full payload. ACP summaries and errors go to stderr; a payload that is not strict JSON is coerced and marked `payload_coerced` |
    | `--no-stream` | Disable live assistant and subagent previews in a terminal; pipes use ordinary output |
    | `--quiet` | Print the native final message without startup notices or live output |
    | `--trajectory PATH` | Also save the run's events to a JSONL file; for an external harness, the trail Garuda recorded |

=== "Advanced toggles"

    | Flag | Use |
    |---|---|
    | `--persistent-shell` | Keep one shell alive across `bash` calls (local workspace, native harness) |
    | `--no-post-edit-diagnostics` | Skip the syntax check after `edit`/`write_file` |
    | `--no-post-edit-lint` | Skip the fast Python (ruff) lint after file edits |
    | `--no-bootstrap` | Skip the session-start environment probe |
    | `--no-verifier` | Accept the model's first final answer without the completion gate |
    | `--no-three-step-summary` | Turn off the three-step summarizer used when context is compacted |

Exit: `0` completed, `1` failed, `2` refused before start, `3` a `--no-edits`
run changed the workspace, `130`/`143` interrupted.

Without `--json`, an ACP run prints readable lines: the agent's streamed reply
joined into text per turn, `[thought]` summaries, one `[tool] <title> (<kind>,
<status>)` line per tool call and status update, `[diff] <path> (+N -M)` per
file edit, a bounded `[plan] N steps: …` summary per plan update, and
`[approval]`, `[usage]`, `[lifecycle]` and `[error]` lines. Tool output and
diff text are never printed there; `--json` prints every normalized event in
full. The persisted session events are the same either way. ACP completion
means the harness ended its turn, not that Garuda verified the result; see
[External harnesses](../guides/external-harnesses.md).

### `garuda chat`

An interactive native session with `y/N` permission prompts (API key needed).
There is no `-t`: type tasks at the `task>` prompt and finish with an empty
line or ++ctrl+d++. `@name` in any message attaches that session's brief to
that turn.

```bash
garuda chat --agent plan --permission-mode readonly --with retry-fix
```

| Flag | Use |
|---|---|
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | As for `garuda run` |
| `--workspace DIR` | Workspace root (default `.`) |
| `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker` or `remote` (`container` is `garuda run` only) |
| `--docker-image IMAGE`, `--docker-host HOST` | As for `garuda run` (default image `ubuntu:22.04`) |
| `--agent NAME` | Agent (default `build`) |
| `--agent-file PATH` | Chat with a definition file instead of a named agent |
| `--agents-dir DIR`, `--mcp-config PATH` | As for `garuda run` |
| `--with NAME`, `--with-id FULL_ID`, `--allow-cross-project-context` | Attach briefs to the first turn, as for `garuda run` |
| `--mode MODE` | Run posture: `interactive` (default), `readonly`, `eval` or `rigorous` (`standard` = `interactive`) |
| `--permission-mode MODE` | `smart`, `readonly`, `auto` or `yolo`; overrides the profile and `--mode` |
| `--json` | Keep stdout as JSONL events |
| `--no-stream` | Disable the live preview |

Exit: `0` when you end the session.

### `garuda recipe run`

Run a multi-step YAML recipe on the native harness (API key needed). An invalid
recipe, step agent or parameter refuses before any step runs with a typed
`recipe.*` error (exit 2). See
[Run a multi-step recipe](../use-cases/automate.md#run-a-multi-step-recipe).

```bash
garuda recipe run recipes/triage.yaml --param issue=142 --workspace .
```

| Flag | Use |
|---|---|
| `RECIPE` | Path to the recipe YAML |
| `--param KEY=VALUE` | Recipe parameter (repeatable) |
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | As for `garuda run` |
| `--workspace DIR` | Workspace root (default `.`) |
| `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker` or `remote` (`container` is `garuda run` only) |
| `--docker-image IMAGE`, `--docker-host HOST` | As for `garuda run` (default image `ubuntu:22.04`) |
| `--agents-dir DIR`, `--mcp-config PATH` | As for `garuda run` |

## Starters

Starters are packaged, previewable journeys over the existing flow and role
owners. See [Ready-to-use workflows](../use-cases/workflows.md).

### `garuda starter list`

The five packaged starters and whether your configuration can run each.

```bash
garuda starter list --json
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project whose configuration readiness is checked (default `.`) |
| `--json` | One JSON document |

Static readiness also checks that a read-only ACP role has a configured
confinement image and a Docker executable; it performs no Docker probe.

### `garuda starter show`

A starter's fields, supported options and readiness. `run-flow` has no readiness of
its own: that depends on the flow you choose, and `garuda starter run run-flow
--flow NAME --goal TEXT --preview` shows it.

```bash
garuda starter show build-review
```

| Flag | Use |
|---|---|
| `STARTER_ID` | `plan-change`, `plan-feedback`, `build-review`, `run-with-role`, `ask-role` (or `run-flow`, reachable by id only) |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

### `garuda starter run`

Compile the starter's inputs and sources, then preview (`--preview`) or start
it through the existing flow or role owners. `--preview` performs no process,
model, network, admission or store write; a start recompiles and revalidates
before dispatch.

```bash
garuda starter run plan-change --goal "Explain reconnect status" --constraints "Keep retry behavior" --preview
garuda starter run build-review --goal "Add reconnect status" --source docs/design.md
garuda starter run run-with-role --role coder --goal "Add reconnect status" --check "pytest -q" --isolation worktree
garuda starter run ask-role --question "Where is reconnect behavior defined?"
garuda starter run run-flow --flow plan-only --goal "Explain reconnect status" --preview --json
```

| Flag | Use |
|---|---|
| `STARTER_ID` | The starter to run |
| `--workspace DIR` | Project (default `.`) |
| `--json` | Runtime progress on stderr and one result document on stdout |
| `--preview` | Show the compiled task, roles and pipeline without starting anything |
| `--goal TEXT` | The goal (`plan-change`, `build-review`, `run-with-role`, `run-flow`) |
| `--requirements TEXT` | Requirements to include (planning starters) |
| `--exclude TEXT` | What is out of scope (planning starters) |
| `--constraints TEXT` | Constraints to keep (planning starters) |
| `--feedback TEXT` | The feedback to act on (`plan-feedback`) |
| `--current TEXT` | Current behaviour (`plan-feedback`) |
| `--desired TEXT` | Desired behaviour (`plan-feedback`) |
| `--question TEXT` | The question (`ask-role`) |
| `--role NAME` | Role to use (`run-with-role` defaults to `defaults.role`, else the coder; `ask-role` to the reviewer) |
| `--variant NAME` | `build-review` variant; `pair` needs `--plan-artifact` |
| `--plan-artifact FLOW:STEP:ATTEMPT` | A validated plan to build from (`build-review --variant pair`, `plan-feedback`) |
| `--flow NAME` | The flow `run-flow` runs: any flow `garuda flow list` shows |
| `--source REF` | Context reference (repeatable): a repository-relative regular file (optionally `#section`), `session:NAME` or `session-id:FULL_ID` |
| `--allow-cross-project-context` | Allow a `session-id:` source from another project |
| `--name NAME` | Session name (`run-with-role`) |
| `--isolation MODE` | `shared`, `worktree` or `auto` (`run-with-role`) |
| `--bg` | Queue it in the background (`run-with-role`) |
| `--check COMMAND` | Acceptance check (repeatable; `run-with-role` and `run-flow`) |

The flow starters (`plan-change`, `plan-feedback`, `build-review`) refuse
`--check`, `--name`, `--bg` and `--isolation`, and `ask-role` and `run-flow` refuse
the flags they do not list, with `starter.option_unsupported` naming the flag;
`build-review` selects authorized configured checks itself and the equivalent
`garuda flow run` command accepts `--check`. `run-flow` previews name where the
flow is defined (`provenance.flow_origin`); a project flow adds the warning
`flow.project_source`, and a role the project file chose refuses
(`starter.project_role`). Its `--json` preview adds a `pipeline`: each step's
roles with runtime, model, effort and effective permission, inputs, outputs,
review, retries, `limits`, `long_run` and the owned one-hour backstop for a
step without a deadline. A `long_run` step on a non-ACP role refuses
(`flow.long_run_unsupported`). Exit: `0` on a preview or a completed start,
`2` on a refusal.

### `garuda starter result`

Read a starter session's stored evidence: process, work and outcome, review
(never an acceptance receipt), verification, coverage and an explicit next
action. Historical evidence only; it does not probe the current workspace.

```bash
garuda starter result 3f2a9c1e --json
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix, name or `latest` in the project, resolved as `sessions show` resolves it |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |
| `--limit N` | Records per page (default `50`) |
| `--offset N` | First record of the page (default `0`) |

A limited page or missing records stay incomplete and offer inspection rather
than an all-clear.

### `garuda starter example`

Create the packaged retry-client project in a new directory outside existing
repositories, initialize and commit local Git, and install nothing.

```bash
garuda starter example reconnect ~/garuda-reconnect
```

| Argument | Use |
|---|---|
| `EXAMPLE` | `reconnect` |
| `DIRECTORY` | A new directory; an existing target refuses (`starter.example_conflict`) |

## Sessions

### `garuda sessions`

This project's recent sessions: ID prefix, name, state, queue position, update
time and task.

```bash
garuda sessions --limit 5
```

| Flag | Use |
|---|---|
| `--limit N` | Most recent sessions to list; an integer ≥ 1 (default `20`); `0`, a negative or a non-integer value is a usage error (exit 2). The JSON-RPC `sessions` method answers `-32602` for the same input |
| `--json` | The shared read model the dashboard serves, with `unreadable_sessions: {"count", "ids"}` |

A session whose record is damaged (a `meta.json` that is not a JSON object or
has no `session_id`, an unreadable file, a field the row cannot be built from) is left out, as the
dashboard leaves it out; the table says on stderr how many were left out and
names them.

### `garuda sessions show`

One session in full: state, queue, pending approvals, flow, and what it ran as
(`workspace_kind`, `adapter`, `agent_segment`, `acp_session.session_request`,
`acp_mode`, `initial_selection`, and `reported_model` beside `model`). Nested
values print as indented `key: value` lines; `--json` is the exact record.

`reported_model` is the model the harness reported running in its ACP usage
updates; it falls back to the model the agent confirmed selecting only when no
usage update named one. `requested_model` is the model asked for. When Garuda
set a model and the harness ran a different one, `model_mismatch` names both
(`{requested, reported}`), and `garuda run` prints one line with the run summary (stdout, or stderr under `--json`) when the
run ends:

```text
[garuda] warning: claude ran claude-sonnet-5-5, not the requested haiku
```

Claude Code, for example, swaps the `haiku` alias for sonnet in plan mode.
Names are compared like [reported models](../workflows/defining-flows.md#reported-models),
so an alias of the model that ran is no mismatch. The warning does not stop the run.

```bash
garuda sessions show retry-fix --json
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

### `garuda sessions cancel`

Stop a background session: remove it from the queue or stop its worker. It
also revokes a pending quota continuation.

```bash
garuda sessions cancel retry-fix
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `--workspace DIR` | Project (default `.`) |

### `garuda sessions merge`

Check a worktree session's work merged into a branch, in Docker with no
network, and publish it as `refs/garuda/integration/<session>`. It never
changes your checkout; it prints the command that applies the commit. A failed
check prints its exit code and the last 2000 characters of its output
(redacted). Each check container is labelled `garuda.check=<session>`, so
`garuda runtime recover --session <session>` removes one left by a killed merge.

```bash
garuda sessions merge retry-fix --check "pytest -q" --into main
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `--check COMMAND` | Check to run against the merged tree (repeatable; required, else `integration.no_trusted_check`) |
| `--into BRANCH` | Destination branch (default: the current branch) |
| `--image IMAGE` | Docker image for the checks (default `python:3.12-slim`) |
| `--timeout SEC` | Per-check timeout (default `600`) |
| `--workspace DIR` | Project (default `.`) |

Exit: `0` published, `2` refused (`integration.*`, `worktree.*`). A flow that
has not settled refuses with `integration.flow_unsettled`.

### `garuda sessions remove-worktree`

Remove a worktree session's worktree once its work is published.

```bash
garuda sessions remove-worktree retry-fix
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `--force` | Remove even if the work was never published (otherwise `worktree.unmerged`) |
| `--workspace DIR` | Project (default `.`) |

### `garuda sessions fork-preview`

Validate a context fork without launching work or restoring files: effective
checkpoint index, provenance and stale evidence. Admission and artifact
inheritance are not checked, so a successful preview can still be refused by
the real fork. ACP and flow sessions refuse with `fork.source_not_native`.

```bash
garuda sessions fork-preview latest --at 12 --json
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix, name or `latest` |
| `--at INDEX` | Inclusive zero-based checkpoint message index (required) |
| `--all-projects` | Select across projects; with `latest`, the newest session anywhere |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

### `garuda sessions cleanup-workers`

Retire proven settled editing-worker repositories of a parent session. Retained
or unknown ownership and unintegrated data are kept.

```bash
garuda sessions cleanup-workers 3f2a9c1e
```

| Flag | Use |
|---|---|
| `SESSION` | Parent session id, unique prefix or name |
| `--workspace DIR` | Project (default `.`) |

### `garuda sessions discard-worker`

Explicitly discard one proven-orphan editing-worker repository; rechecks
ownership and settlement and requires released parent ownership.

```bash
garuda sessions discard-worker 3f2a9c1e worker-2
```

| Flag | Use |
|---|---|
| `SESSION` | Parent session id, unique prefix or name |
| `CANDIDATE` | Exact editing-worker candidate id |
| `--workspace DIR` | Project (default `.`) |

### `garuda approvals list`

A running session's parked approvals, each with its request digest.

```bash
garuda approvals list retry-fix
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `--workspace DIR` | Project (default `.`) |
| `--json` | Print the pending request records |

### `garuda approvals answer`

Answer one parked approval from another terminal. The answer is bound to that
exact request and only the first answer counts.

```bash
garuda approvals answer retry-fix ap-7 --allow --digest 9b1c…
```

| Flag | Use |
|---|---|
| `SESSION` | Session id, unique prefix or name |
| `APPROVAL_ID` | The id `approvals list` prints |
| `--allow` | Allow the request |
| `--deny` | Refuse the request |
| `--digest D` | Refuse unless the pending request has this digest |
| `--workspace DIR` | Project (default `.`) |

Exit `2` with `approval.not_found` (no such parked request),
`approval.invalid_id` (an id that could name a file outside the approvals
folder), `approval.answered`, `approval.stale_request`, `approval.expired`,
`approval.owner_gone` (the run that parked it has exited), `approval.refused`
or `approval.unavailable`.

## Flows

### `garuda flow list`

The flows you can run here: packaged ones and those in the user or project
`garuda.yaml` (a same-name flow replaces a packaged one), each with its source
(`packaged`, `user` or `project`), step count, roles and any roles not defined.

```bash
garuda flow list --json
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--json` | One object per flow: `name`, `source`, `description`, `steps`, `roles`, `missing_roles` |

### `garuda flow new`

Describe a workflow in plain words; one of your roles drafts it, read-only,
Garuda checks it, and it is added to your user `garuda.yaml` only after a yes in
a terminal. [Create a flow from a description](../workflows/describe-a-flow.md)
explains the preview and the errors.

```bash
garuda flow new "Plan the change, build it, then have another agent review it"
garuda flow new -f description.md --role planner --name weekly-report
```

| Flag | Use |
|---|---|
| `DESCRIPTION` | What the flow should do; asked for in a terminal when left out |
| `-f FILE`, `--file FILE` | Read the description from a file |
| `--role ROLE` | Your role that writes the draft (default: `defaults.role`, else `planner`, `lead`, `coder`, then any other that can) |
| `--name NAME` | The new flow's name (default: the draft names it) |
| `--workspace DIR` | Project whose flow names count as taken too (default `.`) |

Exit `0` when the flow was added or you said no, `1` when the agent says a flow
cannot do it, `2` for any refusal (`Error: CODE: message`). Only the first
changes a file. There is no `--yes`.

### `garuda flow skill`

Print the guide an agent needs to write flows, or install it as a skill for
Garuda, Claude Code or Codex. A copy that differs is never overwritten
(`flow.skill_not_installed`).

```bash
garuda flow skill --install claude
```

| Flag | Use |
|---|---|
| `--install AGENT` | Install the guide as a skill for `garuda`, `claude` or `codex`, in that agent's own user skills folder. Without it, the guide is printed |

### `garuda flow run`

Run a flow by name. Each step runs as its role; step `limits`
(`deadline_min`, `silence_min`, `tool_silence_min`) stop a step that overruns or
goes silent, and a `long_run` step (`max_hours`, `max_turns`, …) continues over
several harness sessions.
With `--check`, the checks run under the flow's retained workspace owner
before the workspace is released (Linux only). A flow with a
[delegate step](../workflows/research-flows.md), such as the packaged
`research`, refuses `--check` before any step (`flow.delegate_verification_unavailable`)
unless `approvals.owned_delegate: true` is in your user `garuda.yaml`
([delegate steps in a checked flow](../workflows/checked-flows.md#delegate-steps-in-a-checked-flow)).

```bash
garuda flow run plan-build-review -t "Add bounded retry handling" --check "pytest -q"
garuda flow run plan-build-review -f task.md --isolation worktree
```

| Flag | Use |
|---|---|
| `NAME` | A flow `garuda flow list` shows |
| `-t, --task TEXT` | Task. An empty task refuses with `task.missing` (exit 1) |
| `-f, --file PATH` | Read the task from a file |
| `--workspace DIR` | Project (default `.`); `workspace.missing` or `workspace.not_directory` refuse (exit 2) |
| `--check COMMAND` | Acceptance check run under the flow's retained workspace owner (repeatable; Linux only) |
| `--isolation MODE` | `shared`: run in your checkout; `worktree`: run in the flow's own Git worktree from `HEAD`, checkpointing each step attempt. Default: the flow's `isolation`, else `shared` |

As soon as the flow is admitted, before its first step starts, `flow run` writes
`[garuda] flow FLOW_ID started (watch: garuda flow show FLOW_ID)` to stderr, so
the flow can be watched from another shell while it runs; stdout is unchanged.

Exit: `0` completed; `3` stopped (stderr names the stop code and the last
stdout line is `{"flow_session": …, "state": "stopped", "code": …}`); `2`
refused before the first step; `130` (Ctrl-C) or `143` (SIGTERM) interrupted
(`flow.interrupted` when the step's processes are proved gone, so
`garuda flow resume` runs the step again; `flow.quarantined` otherwise). A Claude
step that hits its usage limit parks as `flow.quota_wait`; see
[`garuda recovery enable`](#garuda-recovery-enable).

### `garuda flow show`

A flow's steps, attempts, receipts and outputs; a checked flow's verification
with one line per check; a stopped flow's stop code, step and message, with a
failed step's cause. A worktree flow also lists its worktree and numbered
checkpoints. Under a delegate step's attempt it prints one line per worker
round (`round 1: 3 workers, 2 done, 1 failed (r1-us: ran past its deadline)`)
and the lead's final decision (`lead: summary on turn 3`), and with a citer the
citation pass (`citations: done`, or `citations: failed (CODE)`). Under an
`orchestrate` step's attempt it prints a task table (round, task, agent, runtime
and model, status, files changed), why each task that is not done is not, the
lead's last decision, the session count and what was combined. `(reused)` marks a
task an earlier attempt finished. In file names, control characters show as `?`.

Without `FLOW`, it lists this project's recent flow sessions, newest first:
the full id, flow name, state (as `garuda sessions` reports it: `working` while
its process runs) and last update, so a running flow's id can be found.

```bash
garuda flow show latest
garuda flow show latest --json
garuda flow show
garuda flow show --json --limit 5
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest`; an unknown one refuses with `flow.session_not_found`, a non-flow session with `flow.not_a_flow`. Omit it to list recent flow sessions |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in, or whose flows are listed |
| `--limit N` | Without `FLOW`: most recent flow sessions to list (default 20) |
| `--json` | Without `FLOW`: `{"flows": [...]}`, each with `flow_session`, `flow`, `state`, `flow_state`, `updated_at`, `task`. With it, the whole trajectory: journal, then every attempt with role, runtime, model and `model_source`, `adapter_version`, effort, fallback, timings, artifact digests, outcome, error code, approval counts and usage, plus `verification` and `checkpoints`. See [Study a flow run](../workflows/run-watch-resume.md#study-a-flow-run) |

### `garuda flow export`

Write the same trajectory as owner-only JSONL (mode 0600): `flow`, `journal`,
each `attempt` followed by its step session's ACP `event` records, one `check`
record per flow check, and `summary`. Native transcripts are never exported.

```bash
garuda flow export latest --out flow.jsonl
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest` |
| `--out FILE` | File to write, or `-` for standard output (required) |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in |

### `garuda flow resume`

Continue a stopped flow after its last receipted step; a step is never
replayed. An unchecked CLI flow resumes from any settled stop. A checked flow
resumes only from the step stops listed under
[Flow resume and recovery](troubleshooting.md#flow-resume-and-recovery), and
continues a crashed attempt it can prove closed (`flow.owner_lost`).
Interrupted steps with no settled outcome (`flow.quarantined`) and started
checks are never replayed. A flow whose own process still runs refuses with
`flow.resume_in_progress` and is left untouched. A dashboard-started flow refuses with
`flow.operation_managed`: only the dashboard's owned resume continues it.

Like `flow run`, it writes `[garuda] flow FLOW_ID started (watch: garuda flow
show FLOW_ID)` to stderr before its next step starts.

```bash
garuda flow resume latest
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest` |
| `--workspace DIR` | Project (default `.`) |

Exit codes as for `garuda flow run`.

### `garuda flow signoff`

Show or answer the artifact a flow waits on at a
[sign-off step](../workflows/defining-flows.md#sign-off-steps)
(`flow.signoff_wait`). Without `--approve` or `--reject` it prints the
artifact, its sha256, when it was requested and when it expires. An answer is
recorded once, bound to that sha256, and acts at the next `garuda flow resume`.

```bash
garuda flow signoff latest
garuda flow signoff latest --approve --digest SHA256
garuda flow signoff latest --reject --note "Keep the old flag working"
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest` |
| `--approve` / `--reject` | Record an answer (one of them) |
| `--note TEXT` | With `--reject`: up to 4,000 characters sent back, fenced, to the step that produced the artifact |
| `--digest SHA256` | Refuse (`signoff.stale`) unless the waiting artifact still has this digest |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in |

Exit 0 when it showed the artifact or recorded the answer. Exit 2 on a refusal:
`signoff.not_pending` (also after an answer, until `garuda flow resume`),
`signoff.stale`, `signoff.expired`, `signoff.already_decided`,
`signoff.note_invalid`, or `signoff.invalid` (a damaged sign-off record or
artifact, or a `--digest` that is not 64 lowercase hex characters).

### `garuda flow rollback`

Restore a stopped worktree flow's files to checkpoint `N` after checkpointing
the current state. Refuses while the flow runs (`flow.running`) and for a
shared flow (`flow.rollback_shared`). See
[Worktree flows and checkpoints](../workflows/long-running-steps.md#worktree-isolation-and-checkpoints).

```bash
garuda flow rollback latest --to 2
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest` |
| `--to N` | Checkpoint number, as `garuda flow show` lists it (required) |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in |

### `garuda flow publish`

Push an approved worktree flow's work as the branch `garuda/<flow id>` and open
a pull request with `gh`. Off unless `publish.enabled: true` is in your user
`settings.yaml` (`publish.disabled`). It prints what it will push and where,
then asks; it refuses when the flow is not approved, a checked flow's checks
did not pass, or the worktree changed after the approval. See
[Publish a flow and follow its pull request](../workflows/publish-and-follow.md).

```bash
garuda flow publish latest --yes
```

| Flag | Use |
|---|---|
| `FLOW` | Flow session id, unique prefix, name or `latest` |
| `--yes` | Push without asking (the plan is still printed); required without a terminal |
| `--title TEXT` | Pull request title |
| `--base BRANCH` | Branch to open the pull request into (default: the checkout's current branch) |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in |

Exit: `0` pushed and opened, `1` you declined, `2` refused (nothing pushed).
If `gh` fails after the push, run it again: it finishes the same publish with
the same commit.

### `garuda flow follow`

Watch a published flow's pull request. A failing required check, or a new
comment from an author in `publish.allowed_commenters`, starts a reviewed
round; only a fresh approval is pushed. Garuda never merges.

```bash
garuda flow follow latest --once
```

| Flag | Use |
|---|---|
| `FLOW` | The published flow's session id, unique prefix, name or `latest`; a round flow stands for the flow it is a round of |
| `--once` | Poll once, run at most one round, then exit |
| `--workspace DIR` | Project whose sessions a prefix, name or `latest` is looked up in |

Exit: `0` the pull request was merged or closed (or `--once` finished), `2` a
refusal or a stop (`follow.max_rounds`, `follow.no_change`,
`follow.round_stopped`, `follow.head_changed`, `follow.workspace_changed`);
run it again to continue.

### `garuda notify test`

Send a `notify.test` event to every sink of the `notify` entry in your global
settings file and print one line per sink. The webhook URL is never printed.
See [Get told when a flow stops or waits](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits).

```bash
garuda notify test
```

Exit: `0` every sink worked, `1` a sink failed, `2` `notify` is not set or invalid.

## Quota recovery

`garuda recovery` continues eligible sequential CLI flows after a Codex or
Claude Code usage limit resets, even when the original process has exited. It
enrolls only flows started after it was enabled; dashboard, checked,
parallel, delegate, retrying and branching flows report an explicit `unsupported` state. Every subcommand
accepts `--root PATH`, which selects the private store for that invocation
only. To move the store for enrollment too, export `GARUDA_RECOVERY_ROOT`
before enabling recovery and before starting flows. `status`, `tick` and
`cancel` print JSON. See
[Continue quota-stopped Codex and Claude flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows).

### `garuda recovery enable`

Record the current Python entry point and Codex executable, and install one
user-cron entry at minute 27 each hour (or a macOS LaunchAgent).

```bash
garuda recovery enable
garuda recovery enable --backend launchd
```

| Flag | Use |
|---|---|
| `--root PATH` | Private recovery store for this command (operator override) |
| `--backend NAME` | `cron` (default) or `launchd` (macOS only, opt-in) |

### `garuda recovery disable`

Disable automatic dispatch and remove Garuda's scheduler entry. It does not
stop a flow that already dispatched.

```bash
garuda recovery disable
```

| Flag | Use |
|---|---|
| `--root PATH` | Private recovery store for this command |

### `garuda recovery status`

Persisted enablement, verified installation (with the mismatch reason), tick
health (last attempt, result, dispatch) and each saved continuation. It does
not launch work or probe quota.

```bash
garuda recovery status
```

| Flag | Use |
|---|---|
| `--root PATH` | Private recovery store for this command |

### `garuda recovery tick`

Check quota now and dispatch at most one eligible continuation. Missing or
temporarily unavailable quota evidence stays `waiting-for-quota` with a reason.

```bash
garuda recovery tick
```

| Flag | Use |
|---|---|
| `--root PATH` | Private recovery store for this command |

Exit: `3` when a flow is blocked or uncertain, `2` when the store or scheduler
fails.

### `garuda recovery cancel`

Cancel one pending continuation; work that already dispatched is refused.
`garuda sessions cancel FLOW` reaches the same path.

```bash
garuda recovery cancel 7c41d0aa-…
```

| Flag | Use |
|---|---|
| `FLOW_SESSION` | The flow session id |
| `--root PATH` | Private recovery store for this command |

## Triggers

`garuda triggers` starts flows by themselves, from the
[`triggers`](configuration.md#triggers-in-settingsyaml) block of your own global
settings file. How to use it: [Triggers](../features/triggers.md). Every subcommand
accepts `--root PATH`, another private folder for that one command. Exit codes:
`0` on success, `2` when it was refused or the timer failed.

### `garuda triggers enable`

Turn triggers on and install a timer that looks every minute. Times that have
already passed do not run. Run it again to repair the timer.

```bash
garuda triggers enable
garuda triggers enable --backend cron
```

| Flag | Use |
|---|---|
| `--backend NAME` | `cron` or `launchd` (default: `launchd` on macOS, else `cron`) |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers disable`

Turn all triggers off and remove the timer. A run that already started goes on.

```bash
garuda triggers disable
```

| Flag | Use |
|---|---|
| `--root PATH` | Private trigger store for this command |

### `garuda triggers list`

Each trigger, its next run, what runs now and the last result.

```bash
garuda triggers list --json
```

| Flag | Use |
|---|---|
| `--json` | The same as JSON |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers test`

Show the exact command a trigger would run and check that its folder, flow and
roles exist. Starts nothing and writes nothing. Exit: `2` when it would not start.

```bash
garuda triggers test nightly-audit
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers run`

Start a trigger's flow now, under the same limits. Refused while triggers are
off, while the trigger is paused, and while a run of it has not ended. Exit: `3`
when it did not start.

```bash
garuda triggers run nightly-audit
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers history`

A trigger's events, newest first, with each run's flow id and the reason for
each skipped one.

```bash
garuda triggers history nightly-audit --limit 5
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--limit N` | Most events to list (default 20) |
| `--json` | The same as JSON |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers pause`

Stop one trigger from starting runs. A run that already started goes on.

```bash
garuda triggers pause nightly-audit
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers resume`

Let a paused trigger start runs again, from now on.

```bash
garuda triggers resume nightly-audit
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers tick`

Look for due triggers once and start them. The timer runs this. Exit: `3` when
something needs you; the output names it.

```bash
garuda triggers tick
```

| Flag | Use |
|---|---|
| `--root PATH` | Private trigger store for this command |

### `garuda triggers serve`

Receive webhooks for the triggers with `on: {webhook: ...}`, until you stop it. It
listens on this computer only: another address is refused with `triggers.not_local`.
See [Start a flow from a webhook](../features/triggers.md#start-a-flow-from-a-webhook).

```bash
garuda triggers serve
garuda triggers serve --port 9000
```

| Flag | Use |
|---|---|
| `--host ADDRESS` | Local address (default `127.0.0.1`) |
| `--port N` | Port (default `8775`) |
| `--root PATH` | Private trigger store for this command |

### `garuda triggers webhook`

Print a webhook trigger's address. The first time it also makes the secret and
shows it, once.

```bash
garuda triggers webhook ci-failed
garuda triggers webhook ci-failed --new-secret
```

| Flag | Use |
|---|---|
| `NAME` | The trigger's name |
| `--new-secret` | Replace the secret; the old one stops working at once |
| `--port N` | The listener's port, for the printed address (default `8775`) |
| `--root PATH` | Private trigger store for this command |

## Configuration and setup

### `garuda init`

Propose a user `garuda.yaml` (roles for the harnesses it finds) or, with
`--project`, the project's checks from marker files. It writes only after
confirmation.

```bash
garuda init --model claude=claude-sonnet-4-5 --yes
garuda init --flows split-build-review,research
garuda init --flows all --model claude=sonnet --model claude=opus
garuda init --project
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--project` | Propose the project file: checks from marker files (needs a terminal, since it needs trust) |
| `--model HARNESS=ID` | Exact model id to use for a harness (repeatable). With `--flows`, a second model for the same harness is the reviewer's |
| `--flows NAME[,NAME...]` | Also propose every role and opt-in setting these packaged flows need, with each reviewer on another harness or model than the roles it reviews; `all` names every packaged flow. See [Roles and opt-in settings for packaged flows](../workflows/roles.md#roles-and-opt-in-settings-for-packaged-flows) |
| `--yes` | Confirm without asking (not for `--project`) |

Exit `2` with `init.requires_confirmation` when there is no terminal and no
`--yes`; with `init.flows_unknown` (listing the valid names) for a name that is
not a packaged flow; with `init.flow_unsupported` when a chosen flow cannot run
on any harness found (`research` needs Claude Code); and with
`init.flows_project` for `--flows` with `--project`.

### `garuda doctor`

Validate global settings and `garuda.yaml`, check the harnesses your roles use
(fallbacks included: executable, version, login), leases and worktrees. Each
line carries a code and a fix.

```bash
garuda doctor --runtime codex --json
garuda doctor --recover-project-ids
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--runtime ID` | Also check this harness (repeatable; by default only those your roles use) |
| `--json` | One JSON document |
| `--recover-project-ids` | Rebuild session project ids after the project key was lost |

Exit `1` on an error.

### `garuda config show`

The effective `garuda.yaml` and where each value came from, or one flow to
copy into your file.

```bash
garuda config show
garuda config show --flow plan-build-review
garuda config show --flow pair --json
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--flow NAME` | Print one flow (packaged or yours); an unknown one refuses with `flow.unknown` |
| `--json` | `config`, `provenance` (key to source) and `withheld` (project keys left out until trusted); `config` is `null` without a `garuda.yaml`. With `--flow NAME`: `name`, `source`, `roles` and the `flow` definition |

### `garuda config check`

Check each role and fallback before a run: model, effort and the harness mode
its permissions select.

```bash
garuda config check --probe
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--probe` | Launch each external harness once, without a prompt, and check what it offers for the role model |
| `--json` | One JSON document |

Design advice about your flows follows the role rows as `[advice] ...` lines (with `--json`, rows with `status: advice` and a `code`); it never changes the exit code
([Design advice](../workflows/defining-flows.md#design-advice)).

Exit `1` on an error, `2` when the configuration cannot be loaded.

### `garuda config trust`

Review and trust this project's `garuda.yaml` checks and native models (exact
bytes). Needs a terminal (`config.trust_requires_terminal`).

```bash
garuda config trust
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |

### `garuda config migrate`

Preview or write the user `garuda.yaml` that carries `settings.yaml`'s runtimes
and capacity. It never removes anything from `settings.yaml`. An unreadable
`settings.yaml` is refused as `config.invalid` (exit 2) and nothing is written.

```bash
garuda config migrate --write
```

| Flag | Use |
|---|---|
| `--write` | Write it, keeping a timestamped backup of any existing file |

### `garuda mcp list`

The resolved MCP config files and each server's tools. Untrusted project
servers are listed but never started.

```bash
garuda mcp list --no-connect
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--mcp-config PATH` | Explicit config path (skips discovery and merge) |
| `--no-connect` | Only show configured servers; do not connect to enumerate tools |

A malformed required entry refuses with `mcp.config_invalid` (exit 2).

### `garuda mcp trust`

Show each untrusted project MCP server, what it would run or contact, and ask
before trusting it.

```bash
garuda mcp trust github --yes
```

| Flag | Use |
|---|---|
| `NAMES` | Server names (default: every untrusted one) |
| `--workspace DIR` | Project (default `.`) |
| `--mcp-config PATH` | A project config file to review instead of the discovered ones |
| `--yes` | Trust without asking; required without a terminal |

### `garuda lsp list`

The globally configured language servers, where each command resolves, and
ignored project entries. It starts nothing.

```bash
garuda lsp list
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |

## Agents and memory

### `garuda agent list`

Every agent, where it comes from, what it extends, and which ones a nearer
file shadows.

```bash
garuda agent list
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

### `garuda agent show`

Each effective field with its source (`packaged`, `user`, `project`,
`extends:<agent>`, `default`); secrets redacted, unsupported fields labelled.

```bash
garuda agent show reviewer
garuda agent show garuda/build --instruction-sources --json
```

| Flag | Use |
|---|---|
| `NAME` | Agent name or definition file path |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |
| `--raw` | Show text unredacted (local only) |
| `--instruction-sources` | Inspect instruction discovery and loading (native static loading, duplicates and shadowing, ignored fields, potential conflicts) without importing foreign configuration |

### `garuda agent prompt`

The static system prompt section by section, with bytes, characters,
estimated tokens and a digest.

```bash
garuda agent prompt reviewer --json
```

| Flag | Use |
|---|---|
| `NAME` | Agent name or definition file path |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |
| `--raw` | Show text unredacted (local only) |

### `garuda agent check`

Every diagnostic for an agent or file, each with its code, field path and fix.
A qualified name such as `garuda/build` is an agent, not a path.

```bash
garuda agent check .agent/agents/careful-coder.yaml
```

| Flag | Use |
|---|---|
| `TARGET` | Agent name or definition file path (`agent.not_found` if neither) |
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

Exit `1` on an error.

### `garuda agent new`

Write a minimal definition; never overwrites.

```bash
garuda agent new careful-coder --from garuda/build --project
```

| Flag | Use |
|---|---|
| `NAME` | New agent name |
| `--from AGENT` | Agent to extend (default `garuda/build`); one that does not resolve refuses with `agent.not_found` (exit 2) and writes nothing |
| `--project` | Write into this project's `.agent/agents` instead of your agents directory |
| `--workspace DIR` | Project (default `.`) |

### `garuda agent migrate`

Preview a legacy profile as a version 1 definition and confirm it resolves the
same.

```bash
garuda agent migrate .agent/agents/old.yaml --write
```

| Flag | Use |
|---|---|
| `PATH` | The legacy profile |
| `--write` | Replace the file, keeping a backup; refuses if behaviour would change (`agent.migrate_changes_behaviour`) |
| `--accept-tightening` | Write even where version 1 is stricter than the old file |
| `--workspace DIR` | Project the file is judged in (default `.`); a file inside it that turns off a required completion gate is refused (`agent.required_gate`) and not written |

### `garuda memory list`

The note proposals waiting for your review in this project.

```bash
garuda memory list --json
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--json` | One JSON document |

### `garuda memory review`

Accept, edit or reject each pending proposal. It needs a terminal and is the
only way a note becomes memory.

```bash
garuda memory review
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |

### `garuda memory search`

Search accepted notes in this project; stale or unknown sources and possible
conflicts are labelled.

```bash
garuda memory search "retry policy" --limit 3
```

| Flag | Use |
|---|---|
| `QUERY` | 1–200 characters with at least one word |
| `--workspace DIR` | Project (default `.`) |
| `--max-chars N` | Output character budget, 256–4000 (default `2000`) |
| `--limit N` | Maximum notes, 1–10 (default `5`) |

## Interfaces

### `garuda web`

Serve the local dashboard (alias: `garuda dashboard`). Without `--read-only`
it can also start flows and starters (on Linux), answer approvals, log in to and
out of harnesses, and hold conversations with a native model (API key or local
model) or a logged-in external harness. See the [Web dashboard guide](../guides/web-dashboard.md#start-the-dashboard).

```bash
garuda web --read-only
garuda web --allow-workspace . --max-permission smart --no-browser
```

| Flag | Use |
|---|---|
| `--port N` | Port (default `8787`) |
| `--sessions-dir DIR` | Read runs from here instead of the configured sessions root |
| `--agents-dir DIR` | Directory with custom agent profiles |
| `--read-only` | Show every page and change nothing: no conversations, starts, answers or logins |
| `--allow-workspace DIR` | A directory the agent may work in (repeatable; default: the current directory) |
| `--max-permission MODE` | Loosest posture a browser request may ask for: `readonly`, `smart` (default), `auto` or `yolo` |
| `--web-model MODEL` | Default model for dashboard conversations (unset honours bindings) |
| `--web-agent NAME` | Default agent profile for conversations (default `build`) |
| `--allow-agent NAME` | An agent a request may select by name (repeatable) |
| `--web-workspace-kind KIND` | Least confined workspace kind for conversations: `local` (default), `sandbox`, `tmux`, `docker` or `remote`; a browser request may ask only for it or a more confined one |
| `--no-browser` | Do not open a browser automatically |

### `garuda serve`

Run the authenticated JSON-RPC job service on the native harness (API key
needed). Methods are listed in
[Call Garuda over HTTP](../use-cases/automate.md#call-garuda-over-http).

```bash
export GARUDA_SERVE_TOKEN=change-me
garuda serve --port 8765 --allow-agent reviewer --max-jobs 2
```

| Flag | Use |
|---|---|
| `--host HOST` | Bind address (default `127.0.0.1`); non-loopback requires a token |
| `--port N` | Port (default `8765`) |
| `--token TOKEN` | Bearer token (or `GARUDA_SERVE_TOKEN`); generated on loopback when unset |
| `--max-jobs N` | Concurrent jobs for submit/status/result (default `4`) |
| `--allow-agent NAME` | An agent a request may select by name (repeatable; unset: any the operator defines). A request never supplies a definition (`agent.inline_over_http`) |
| `--permission-ceiling MODE` | Loosest permission mode a requested agent may run with: `readonly`, `smart`, `auto` or `yolo` (default: that of `--agent`) |
| `--model-max-concurrency N` | Cap concurrent model calls per provider across jobs (`0` = unlimited) |
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | As for `garuda run` |
| `--agent NAME` | Default agent (default `build`) |
| `--workspace DIR` | Workspace root (default `.`) |
| `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker` or `remote` (`container` is `garuda run` only) |
| `--docker-image IMAGE`, `--docker-host HOST` | As for `garuda run` (default image `ubuntu:22.04`) |
| `--agents-dir DIR`, `--mcp-config PATH` | As for `garuda run` |

With `--allow-agent` or an explicit `--permission-ceiling`, requests cannot
override the operator's workspace, workspace kind, Docker host or image, agent
directory or MCP config (`serve.launch_override_refused`).

## Runtimes

`garuda run --runtime <id>` starts a trusted ACP catalog entry. These commands
inspect runtimes and move sessions between them. See
[External harnesses](../guides/external-harnesses.md).

### `garuda runtime list`

Configured runtimes with health; globally disabled ones read unavailable.

```bash
garuda runtime list --json
```

| Flag | Use |
|---|---|
| `--json` | JSON health records |
| `--workspace DIR` | Workspace whose project runtime refs apply (default `.`) |

### `garuda runtime inspect`

One runtime: executable, version, login and quota.

```bash
garuda runtime inspect claude
```

| Flag | Use |
|---|---|
| `RUNTIME_ID` | Runtime id or alias |
| `--json` | JSON health record |
| `--workspace DIR` | Workspace whose project runtime refs apply (default `.`) |

### `garuda runtime handoff`

Preview (default) or execute a one-shot handoff of a native session to an ACP
runtime. A session an external runtime owns refuses with
`runtime.handoff_external_source`. The native runtime as target refuses with `runtime.handoff_native_target`, a resolved runtime that is not external with `runtime.handoff_not_external`, and an unknown or disabled target with `runtime selection refused`. The preview refuses the same targets `--confirm` does. Every refusal exits 2 with the reason on stderr.

```bash
garuda runtime handoff --session latest --to claude
garuda runtime handoff --session latest --to claude --confirm
```

| Flag | Use |
|---|---|
| `--session S` | Source session id (required) |
| `--to RUNTIME` | Target runtime id (required) |
| `--workspace DIR` | Workspace root (default: the session's recorded workspace) |
| `--confirm` | Execute the handoff transaction; without it only a preview prints |

A session whose `meta.json` is missing, not valid JSON or not a session record
refuses with `Error: session.unreadable: ...` on stderr and exit 2, here and in
`runtime recover` and `runtime reclaim`.

### `garuda runtime resume`

Resume a native session through the normal run lifecycle (API key needed); a
session an external runtime owns refuses.

```bash
garuda runtime resume --session latest -t "Finish the remaining tests"
```

| Flag | Use |
|---|---|
| `--session S` | Session id (required) |
| `-t, --task TEXT` | Continuation task (required) |
| `--workspace DIR` | Workspace root (default `.`) |
| `--agent NAME` | Agent profile (default `build`) |
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | As for `garuda run` |

### `garuda runtime recover`

Classify and recover a session: `resumable`, `rolled_back` or `external`. It
also releases the session's workspace leases and capacity slots (and its flow
steps' slots) once their owner is proved dead with no surviving descendant,
and removes the session's check containers (label `garuda.check=<session id>`:
its `mode: docker` checks, the `sessions merge` checks of that session and the
editing-worker integration checks it ran) whose launching Garuda process is
proved gone; a container of a live process is never touched.

```bash
garuda runtime recover --session 3f2a9c1e --json
```

| Flag | Use |
|---|---|
| `--session S` | Session id (required) |
| `--json` | JSON report |

A recovery refusal (`Error: recovery refused: ...`, exit 1) prints on stderr,
so `--json` stdout is the report or empty. A missing or damaged `meta.json`
refuses with `session.unreadable` (exit 2).

### `garuda runtime reclaim`

Return an `external` (handed-off) session to native once its target is proven
stopped.

```bash
garuda runtime reclaim --session 3f2a9c1e
```

| Flag | Use |
|---|---|
| `--session S` | Session id (required) |

A refusal (`Error: reclaim refused: ...`, exit 1) prints on stderr; a missing or
damaged `meta.json` refuses with `session.unreadable` (exit 2).

### `garuda runtime install`

Install a harness version side by side and pin it. Needs
`harnesses.managed_versions: true` in `~/.agent/settings.yaml`; otherwise it
refuses (exit 2). Running and paused flows keep the copy they started with.

```bash
garuda runtime install claude 0.110.1
garuda runtime install codex-cli 0.163.0
garuda runtime install goose 1.2.0 --package some-npm-package
```

| Flag | Use |
|---|---|
| `RUNTIME_ID` | A configured ACP harness id, or `codex-cli` (the Codex CLI quota recovery runs) |
| `VERSION` | An exact version such as `1.2.3` |
| `--package NAME` | npm package, for a harness Garuda has none for (Garuda knows `claude`, `codex` and `codex-cli`) |
| `--workspace DIR` | Workspace whose project runtime refs apply (default `.`) |

Details: [Keep the harness version a flow started with](../workflows/recovery.md#keep-the-harness-version-a-flow-started-with).

### `garuda runtime support`

A redacted support bundle with versioned failure evidence, or a bounded
selection of it that you preview, capture or export.

```bash
garuda runtime support --session latest
garuda runtime support --session latest --select causes,identities --preview
garuda runtime support --session latest --select causes,identities --capture --confirm-digest DIGEST
garuda runtime support --session latest --select causes,identities --export > diagnostic.json
```

| Flag | Use |
|---|---|
| `--session S` | Session id, unique prefix, session name (in the current project) or `latest` (required) |
| `--select LIST` | Comma-separated categories: `causes`, `identities`, `workspace`, `approvals`, `review`, `acceptance` |
| `--preview` | Print the exact bounded JSON, byte count, expiry and digest |
| `--capture` | Store the unchanged preview in the session-private seven-day snapshot store |
| `--export` | Write the selected sanitized JSON to stdout |
| `--confirm-digest DIGEST` | The digest `--preview` printed; required by `--capture` |

## Evaluation

### `garuda eval dual-model report`

An offline, read-only paired-trial report from completed native sessions. It
launches no model and reads no provider credentials. It refuses incomplete or
non-terminal sessions, ACP sessions, and an existing output unless
`--overwrite`. See [dual-model evaluation](../evaluation/dual-model-routing.md).

```bash
garuda eval dual-model report --task-mix mix.json \
  --baseline fix-1=3f2a9c1e --candidate fix-1=8d0b4e77 \
  --model-version reasoning=claude-sonnet-4-5 --price-source invoice-2026-11 \
  --prompt-revision r42 --output report.json --require-passing-gates
```

| Flag | Use |
|---|---|
| `--baseline TASK=SESSION` | Baseline trial (one per task) |
| `--candidate TASK=SESSION` | Candidate trial (one per task) |
| `--task-mix FILE` | JSON manifest assigning every task to a mix category (required) |
| `--model-version ROLE=VERSION` | Pinned model version provenance (repeatable; `reasoning` required) |
| `--price-source TEXT` | Provider invoice or pinned price source (required) |
| `--prompt-revision TEXT` | Pinned prompt revision identifier (required) |
| `--evidence-scores FILE` | Optional JSON of independent quality scores |
| `--output FILE` | Destination JSON report (required) |
| `--overwrite` | Replace an existing report |
| `--require-passing-gates` | Exit `3` after writing if the release gates do not pass |
| `--sessions-dir DIR` | Root containing the persisted session directories |

## Next steps

<div class="grid cards" markdown>

-   :material-format-list-checks: **Cheat sheet**

    ---

    The same commands grouped by task, ready to copy.

    [:octicons-arrow-right-24: Open the cheat sheet](cheat-sheet.md)

-   :material-file-cog: **Configuration reference**

    ---

    Every `garuda.yaml` and `settings.yaml` key.

    [:octicons-arrow-right-24: Look up a key](configuration.md)

-   :material-lifebuoy: **Troubleshooting**

    ---

    What each error and stop code means and what to do.

    [:octicons-arrow-right-24: Find a code](troubleshooting.md#error-and-stop-codes)

</div>
