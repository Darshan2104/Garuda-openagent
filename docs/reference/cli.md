# CLI reference

Every command and its flags. `--help` on any command (for example `garuda run --help`) is the source of truth
for your installed version. For ready-made examples, see the
[Cheat sheet](cheat-sheet.md).

Top-level usage and help list public commands only. Internal worker and consult
entry points remain callable by Garuda's subprocesses.

`garuda --version` prints the installed version, plus the git commit when Garuda
runs from a checkout. A command group named without its subcommand (for example
`garuda flow` or `garuda eval`) prints that group's help on stderr and exits 2;
bare `garuda sessions` is a command of its own and lists sessions.

## Commands

| Area | Command | Use |
|---|---|---|
| Run tasks | `garuda run -t "…"` | Execute one headless task |
| | `garuda chat` | Interactive session with `y/N` permission prompts |
| | `garuda recipe run file.yaml` | Execute a YAML workflow |
| Starters | `garuda starter list [--workspace DIR] [--json]` | Discover the five packaged starters and configured readiness |
| | `garuda starter show ID [--workspace DIR] [--json]` | Inspect fields, supported options, and readiness |
| | `garuda starter run ID ... [--preview] [--json]` | Compile current inputs and sources; preview or explicitly launch through existing flow/role owners |
| | `garuda starter result SESSION [--workspace DIR] [--json] [--limit N] [--offset N]` | Read selected session evidence, coverage, and an explicit next action. `SESSION` is an id, unique prefix, name or `latest`, resolved as `sessions show` resolves it |
| Sessions | `garuda sessions [--json]` | List recent sessions with state and queue position; `--json` is the same model the dashboard serves |
| | `garuda sessions show S [--json]` | One session in full: the four facts, queue, pending approvals, flow, and what it ran as (`workspace_kind`, `adapter`, `agent_segment`, `acp_session.session_request`, `acp_mode`, `initial_selection`, and `reported_model`: the model the ACP agent reported, beside `model`). Nested values print as indented `key: value` lines; `--json` is the exact record |
| | `garuda sessions fork-preview S --at N [--all-projects] [--json]` | Read-only validation of a context fork; effective checkpoint index, provenance and stale evidence, with admission and artifact inheritance not checked |
| | `garuda sessions cancel S` | Stop a background session, or revoke a pending quota continuation through the shared session Stop path |
| | `garuda sessions merge S --check CMD [--into BRANCH] [--image IMAGE] [--timeout SEC]` | Check a worktree session merged into a branch (in Docker, no network; default image `python:3.12-slim`, 600 s per check) and publish `refs/garuda/integration/<S>`; never changes your checkout |
| | `garuda sessions cleanup-workers S` | Attempt cleanup of proved settled editing-worker repositories; retained or unknown ownership and unintegrated data remain |
| | `garuda sessions discard-worker S CANDIDATE_ID` | Explicitly discard one proven orphan's repository; rechecks ownership and settlement, requires released parent ownership |
| | `garuda sessions remove-worktree S [--force]` | Remove a worktree session's worktree; refuses unpublished work without `--force` |
| | `garuda approvals list S` | List a running session's parked approvals with each request digest |
| | `garuda approvals answer S ID --allow [--digest D]` | Answer one from another terminal (`--deny` refuses); bound to that exact request, one answer only; `--digest` refuses unless the pending request is the one you listed; an id that could name a file outside the session's approvals folder refuses with `approval.invalid_id` and an id with no parked request with `approval.not_found` (exit 2); a request whose run has exited is refused with `approval.owner_gone` (exit 2) |
| | `garuda doctor [--runtime ID] [--json]` | Validate global settings and configuration, check the harnesses your roles use, fallbacks included (executable, version, login), leases and worktrees; exits 1 on an error |
| | `garuda doctor --recover-project-ids` | Rebuild session project ids after the project key was lost |
| Flows | `garuda flow list [--json] [--workspace W]` | The flows you can run here: packaged ones and those in the user or project `garuda.yaml` (a same-name one replaces a packaged flow), each with its source (`packaged`, `user` or `project`), step count, the roles it needs and any of them not defined. `--json` prints one object per flow (`name`, `source`, `description`, `steps`, `roles`, `missing_roles`) |
| | `garuda flow run NAME -t TASK [--workspace W] [--check COMMAND] [--isolation worktree]` | Run a flow, then run repeatable owned checks on Linux before releasing its workspace. `--isolation worktree` (or the flow's `isolation: worktree`; `--isolation shared` overrides that) runs it in its own Git worktree from `HEAD` and checkpoints each step attempt; your checkout is untouched until `garuda sessions merge FLOW`. `-f FILE` reads the task from a file instead of `-t`. An empty or whitespace-only task refuses with `task.missing` (exit 1), and a `--workspace` that does not exist or is not a directory refuses with `workspace.missing` or `workspace.not_directory` (exit 2), before any session or agent starts. `garuda run` refuses the same inputs the same way |
| | `garuda flow show FLOW [--workspace W]` | A flow's steps, attempts, receipts and outputs, a checked flow's verification status with one line per check (status, mode, exit code, duration, redacted command), and a stopped flow's stop code, step and message, with a failed step's cause (its session's error code and redacted detail). `FLOW` is the flow ID, a unique prefix, a name or `latest` (the newest flow in the project); an unknown one refuses with `flow.session_not_found`, a non-flow session with `flow.not_a_flow`. A worktree flow also lists its worktree and checkpoints (`--json`: `checkpoints`) |
| | `garuda flow show FLOW --json` | The whole trajectory: journal, then every attempt in launch order with its role, runtime, model and `model_source` (`role`, `agent` or `session`), `adapter_version`, effort, fallback, `started_at`/`finished_at`/`duration_ms`, artifact digests, step session outcome, error code, approval counts and usage (metered and adapter-reported, kept apart), and the flow's `verification` (verdict and each check's id, redacted command, mode, exit code, duration and candidate, read only). See [Study a flow run](../guides/sessions-and-flows.md#study-a-flow-run) |
| | `garuda flow export FLOW --out FILE` | The same trajectory as owner-only JSONL (`-` for standard output): `flow`, `journal`, each `attempt` followed by its step session's persisted ACP `event` records, one `check` record per flow check, and `summary`. Native transcripts are never exported |
| | `garuda flow resume FLOW` | `FLOW` resolves as for `flow show`. Continue from settled steps. Checked CLI flows can retry a stopped step before checks start when their saved request, workspace and evidence still match. Interrupted steps and started checks are never replayed. A dashboard-started flow refuses with `flow.operation_managed`: only the dashboard's owned resume continues it. |
| | `garuda flow rollback FLOW --to N` | Restore a worktree flow's files to checkpoint `N` (as `flow show` lists them) after checkpointing the current state. Refuses while the flow runs (`flow.running`) and for a shared flow (`flow.rollback_shared`). See [Worktree flows and checkpoints](../guides/sessions-and-flows.md#worktree-flows-and-checkpoints) |
| Quota recovery | `garuda recovery enable [--root PATH]` | Enable future eligible flows and install the hourly user-cron entry; `--root` selects the store for this command only |
| | `garuda recovery disable [--root PATH]` | Disable future automatic dispatch and remove Garuda's cron block; does not stop live work |
| | `garuda recovery status [--root PATH]` | Print persisted enablement, verified local installation and mismatch reason, recorded tick health (last attempt, result, dispatch), plus continuation status; does not launch work or probe quota |
| | `garuda recovery tick [--root PATH]` | Check quota now and dispatch at most one eligible continuation; exits 3 when a checked flow is blocked or uncertain |
| | `garuda recovery cancel FLOW_ID [--root PATH]` | Cancel one pending continuation; refuses work that already dispatched |
| Interfaces | `garuda web` | Serve the local dashboard (alias: `garuda dashboard`) |
| | `garuda serve` | Run the authenticated JSON-RPC job service |
| Agents | `garuda agent list` | Every agent, where it comes from, what it extends, and which ones a nearer file shadows |
| | `garuda agent show NAME [--json]` | Each effective field with its source (`packaged`, `user`, `project`, `extends:<agent>`, `default`); secrets redacted, unsupported fields labelled |
| | `garuda agent show NAME --instruction-sources [--json]` | Opt-in instruction inventory, actual native static loading, duplicates/shadowing, ignored fields and potential conflicts; foreign configuration is not imported |
| | `garuda agent prompt NAME [--json] [--raw]` | The static system prompt by section, with bytes, characters, estimated tokens and a digest |
| | `garuda agent check NAME_OR_PATH [--json]` | Every diagnostic, each with its code, field path and fix; exits 1 on an error. A qualified name such as `garuda/build` is an agent, not a path; a missing agent or file is `agent.not_found` |
| | `garuda agent new NAME [--from AGENT] [--project]` | Write a minimal definition (your agents directory by default); never overwrites |
| | `garuda agent migrate PATH [--write] [--accept-tightening]` | Preview a legacy profile as a version 1 definition (and confirm it resolves the same); `--write` replaces it with a backup, and refuses if behaviour would change. Where version 1 is only stricter, it also needs `--accept-tightening` |
| Memory | `garuda memory list [--json]` | The note proposals waiting for your review in this project |
| | `garuda memory review` | Accept, edit or reject each proposal; needs a terminal, and is the only way a note becomes memory |
| | `garuda memory search QUERY [--workspace .] [--max-chars 2000] [--limit 5]` | Search accepted decisions in this project; labels stale/unknown sources and possible conflicts (maximum 4,000 characters, ten notes) |
| Configuration | `garuda init [--project] [--model HARNESS=ID] [--yes]` | Propose a user `garuda.yaml` (roles) or, with `--project`, the project's checks; writes only after confirmation (without a terminal, `--yes` is required; otherwise it exits 2) |
| | `garuda config show [--flow NAME] [--json]` | The effective `garuda.yaml` and where each value came from, or one flow to copy. `--json` prints the same as one object: `config`, `provenance` (key to source) and `withheld` (project keys left out until trusted); `config` is `null` when there is no `garuda.yaml` |
| | `garuda config migrate [--write]` | Preview or write the user `garuda.yaml` that carries `settings.yaml`'s runtimes and capacity |
| | `garuda config trust` | Review and trust this project's `garuda.yaml` checks and native models (exact bytes; needs a terminal) |
| | `garuda mcp list` | Resolve and inspect MCP configuration |
| | `garuda mcp trust` | Review and trust MCP servers the project's own config defines |
| | `garuda lsp list [--workspace W]` | Show the globally configured language servers and ignored project entries; starts nothing |
| Runtimes | `garuda runtime list [--json] [--workspace W]` | List configured runtimes with health (globally disabled ones read unavailable) |
| | `garuda runtime inspect <id> [--json] [--workspace W]` | Inspect one runtime, login, and quota |
| | `garuda runtime handoff --session S --to R [--workspace W] [--confirm]` | Preview (default) or execute a one-shot handoff of a native session to an ACP runtime; a session an external runtime owns refuses in both with `runtime.handoff_external_source` |
| | `garuda runtime resume --session S -t TASK` | Resume a native session through the normal run lifecycle; refuses a session an external runtime owns |
| | `garuda runtime recover --session S [--json]` | Classify and recover a session: `resumable`, `rolled_back`, or `external`. Also releases its workspace leases and capacity slots (and its flow steps' slots) once their owner is proved dead with no surviving descendant |
| | `garuda runtime reclaim --session S` | Return an `external` session to native once the target is proven stopped |
| | `garuda runtime support --session S` | Print a redacted support bundle with versioned failure evidence |
| | `garuda runtime support --session S --select causes,identities --preview` | Preview the exact bounded diagnostic JSON, byte count, expiry and digest |
| | `garuda runtime support --session S --select causes,identities --capture --confirm-digest DIGEST` | Capture the unchanged preview in the session-private seven-day snapshot store |
| | `garuda runtime support --session S --select causes,identities --export` | Write selected sanitized JSON to stdout; choose any destination with shell redirection |
| Evaluation | `garuda eval dual-model report ...` | Build a paired rollout report from completed native sessions |

`--resume` continues a native session from its transcript. A session of an
ACP runtime continues through the agent's own reload where that is proven for
the adapter version, and otherwise through a new linked session started from
its brief; a session whose owner is still running refuses.

Session arguments (`--resume`, `--fork`, `--session`) accept a full ID, a unique prefix
from `garuda sessions`, a session name, or `latest`. Names, prefixes and
`latest` are looked up in the current project; add `--all-projects` to search
every project. A full ID always resolves.

`sessions fork-preview` accepts `--all-projects` with the same selection semantics
as `run --fork`: `latest` selects the newest session anywhere and prefixes search
across projects. Preview does not build resumed context or inherit artifacts;
successful preview can still be refused by those steps after admission. Both
fork only native sessions: an ACP harness or flow session keeps no message
history, so both refuse it with `fork.source_not_native`.

## Common `run` flags

=== "Task and model"

    | Flag | Use |
    |---|---|
    | `-t, --task TEXT` | Task text |
    | `-f, --file PATH` | Read the task from a file |
    | `--resume ID` | Continue a saved session (ID, prefix, or `latest`: this project's newest) |
    | `--fork SESSION --fork-at MESSAGE_INDEX` | Context-only fork of a terminal native checkpoint through an inclusive zero-based message index; complete tool batches only, fresh workspace evidence, no file/process restoration. See [example](../use-cases/advanced.md#fork-an-earlier-conversation-context) |
    | `--all-projects` | With `--resume latest` or `--fork latest`, take the newest session from any project |
    | `--as RUNTIME` | With `--resume`, continue on another runtime: a new linked session started from the resumed session's brief; does not apply `defaults.role`; pass `--role` to use a role whose harness is that runtime (a `--role` on another harness is refused with `config.conflict`) |
    | `--name NAME` | Name the session (unique in the project; defaults to a slug of the task) |
    | `--bg` | Queue the run and return at once; a detached worker waits without a workspace lease. Effective roles use their runtime’s lane; dynamic role fallback refuses. Activated or ambiguous worker death retains capacity pending cleanup. On an ACP runtime named by the role or `--runtime`, or selected by trusted routing (a rule or `default_runtime`), `--max-turns`, an invalid `--deadline-sec` and the spend caps are refused at admission, as in the foreground. When an enabled runtime classifier would choose, the worker refuses instead and settles the session as `refused` with `background_refusal: run.acp_limit_unenforceable`. Prints the session id |
    | `--no-edits` | Run with read-only permissions and withhold output if the workspace changed (exit 3). ACP runs require Docker confinement |
    | `--harness-mode MODE` | Run the selected external role in this mode of its harness for this run (Claude Code `acceptEdits`, Codex `read-only`, …); it must fit the role's permissions |
    | `--check COMMAND` | An acceptance check run after the session (repeatable); its result is the session's verification |
    | `--role NAME` | Run as a `garuda.yaml` role: its harness, exact model, effort and permission ceiling |
    | `--with NAME` | Attach the brief of a session in this project (repeatable); `@name` in the task does the same |
    | `--with-id FULL_ID` | Attach a session's brief by full id; another project's needs `--allow-cross-project-context` or a yes when asked |
    | `--allow-cross-project-context` | Grant `--with-id` sessions from other projects without asking (headless) |
    | `--model MODEL` | Reasoning model, `provider/model` (alias of `--reasoning-model`) |
    | `--collection-model MODEL` | Optional collection model (needs collection enabled in trusted settings) |
    | `--no-collection` | Turn the collection role off for this run |
    | `--reasoning-effort LEVEL` | `minimal`, `low`, `medium`, or `high` extended thinking |
    | `--thinking-budget TOKENS` | Anthropic extended-thinking budget |

=== "Workspace"

    | Flag | Use |
    |---|---|
    | `--workspace DIR` | Workspace root (default: current directory) |
    | `--isolation MODE` | `shared` (default): edit the workspace; `worktree`: a linked worktree on branch `garuda/<session>`; `auto`: a worktree only while another session edits. Uncommitted source changes are not carried over. Not confinement |
    | `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker`, or `remote`. ACP roles require `local`; a role's native fallback may run otherwise |
    | `--docker-image IMAGE` | Container image for docker/remote (default `ubuntu:22.04`) |
    | `--docker-host HOST` | Remote Docker daemon host |
    | `--docker-memory SIZE` | Container memory limit, e.g. `4g` (default `2g`) |
    | `--docker-cpus N` | Container CPU limit (default `2`) |
    | `--no-network` | Disable container networking for docker/remote (default: bridged) |
    | `--allow-network` | Allow network inside the `sandbox` kind (default: denied) |
    | `--allow-unsandboxed` | Run `sandbox` unconfined if no OS backend exists (default: refuse) |

=== "Agent and permissions"

    | Flag | Use |
    |---|---|
    | `--agent NAME` | Agent definition, such as `build` (native default), `plan`, `explore`, `reviewer`, `harbor`, or your own. For an ACP role, the [role agent projection](../guides/configuration.md#a-roles-agent) applies |
    | `--agent-file PATH` | Select a definition file for a run or chat without changing its trust. For an ACP role, the same [role agent projection](../guides/configuration.md#a-roles-agent) applies. The `agent` inspection commands also accept a path |
    | `--agents-dir DIR` | Profiles directory to use instead of `.agent/agents` and `.garuda/agents` (built-ins still apply) |
    | `--mode MODE` | `interactive` (default), `readonly`, `eval`, or `rigorous` (`standard` = `interactive`) |
    | `--permission-mode MODE` | `smart`, `readonly`, `auto`, or `yolo`; overrides the mode and profile |
    | `--mcp-config PATH` | Explicit MCP config (skips discovery and merge) |
    | `--load-project-tools` | Import `.agent/tools/*.py` (runs repository code) |
    | `--runtime ID` | A trusted runtime ID or alias. Naming one, including `native`, pins it; omit the flag to let routing rules choose (native is the default) |

=== "Limits and output"

    | Flag | Use |
    |---|---|
    | `--max-turns N` | Agent turn limit. Refused on an ACP runtime |
    | `--deadline-sec N` | Wall-clock budget; the agent paces itself and reserves turns to finish. On an ACP runtime the turn is cancelled when it runs out and the session fails with `run.deadline_exceeded` |
    | `--max-run-tokens N` | Token budget (N ≥ 1) shared by the whole native run tree (main, auxiliary, collection worker, rigorous plan/critic and subagent calls); calls reserve before sending. Refused on an ACP runtime |
    | `--max-run-cost-usd X` | Stop admitting calls once reported spend reaches X (finite, > 0); unreported cost stops admission unless `--max-run-tokens` is set. Refused on an ACP runtime |
    | `--json` | Print JSONL events to stdout, each with its full payload. Disables native live text. ACP summaries and errors go to stderr; an ACP payload that is not strict JSON is coerced (non-finite numbers become `null`, other values strings, keys named as `json.dumps` names them) and marked `payload_coerced` |
    | `--no-stream` | Disable live assistant and subagent previews in a terminal; pipes automatically use ordinary output |
    | `--quiet` | Print the native final message without startup notices or live output |
    | `--trajectory PATH` | Also save the run's events to a JSONL file; for an external harness, the trail Garuda recorded (event kinds, turns, request digests) |

=== "Advanced toggles"

    | Flag | Use |
    |---|---|
    | `--persistent-shell` | Keep one shell alive across `bash` calls (local workspace) |
    | `--no-post-edit-diagnostics` | Skip the syntax check after file edits |
    | `--no-post-edit-lint` | Skip the fast Python lint after file edits |
    | `--no-bootstrap` | Skip the session-start environment probe |
    | `--no-verifier` | Accept the model's first final answer without the completion gate |
    | `--no-three-step-summary` | Turn off the three-step summarizer used when context is compacted |

The network and unsandboxed flags are accepted only by `garuda run`.
`--docker-image` and `--docker-host` are also accepted by `garuda chat`,
`garuda serve`, and `garuda recipe run`. `--allow-unsandboxed` permits execution
without an OS sandbox when the backend is unavailable; it does not create an
isolation boundary.

## Other commands

=== "chat"

    `garuda chat` takes the model, workspace, agent, MCP, `--mode`, and
    `--permission-mode` flags of `run`, plus `--json` and `--no-stream`.
    Native assistant and labelled subagent text streams on a TTY; `--no-stream`
    disables the live preview, and `--json` keeps stdout as JSONL. It has no `-t`: type
    tasks at the `task>` prompt, and finish with an empty line or ++ctrl+d++.
    `--with`, `--with-id` and `--allow-cross-project-context` attach briefs to
    the first turn; `@name` in any message attaches that session's brief to
    that turn.

=== "sessions"

    `garuda sessions [--limit N] [--json]` lists this project's recent
    sessions with ID prefix, name, state, queue position, update time, and
    task. `--limit` must be an integer >= 1 (default 20); `0`, a negative or a
    non-integer value is a usage error (exit 2). The JSON-RPC `sessions`
    method applies the same rule and answers `-32602` (invalid params).
    `--json` prints the same model the dashboard serves. The
    subcommands (`show`, `cancel`, `merge`, `remove-worktree`, `cleanup-workers`, `discard-worker`) take
    `--workspace DIR` to pick the project.

=== "web"

    `garuda web` flags are listed in the
    [Web dashboard guide](../guides/web-dashboard.md#start-the-dashboard).

=== "serve"

    | Flag | Use |
    |---|---|
    | `--host HOST` | Bind address (default `127.0.0.1`); non-loopback requires a token |
    | `--port N` | Port (default `8765`) |
    | `--token TOKEN` | Bearer token (or `GARUDA_SERVE_TOKEN`); generated on loopback when unset |
    | `--max-jobs N` | Concurrent jobs (default `4`) |
    | `--allow-agent NAME` | An agent a request may select by name; repeatable (unset: any the operator defines). A request never supplies a definition |
    | `--permission-ceiling MODE` | Loosest permission mode a requested agent may run with (default: that of `--agent`) |
    | `--model-max-concurrency N` | Cap concurrent model calls per provider across jobs (`0` = unlimited). A stream holds its slot until closed (a close that hangs past 5 s releases it) |

    Plus the model, `--agent`, workspace, `--agents-dir`, and `--mcp-config`
    flags. Methods are listed in
    [Call Garuda over HTTP](../use-cases/automate.md#call-garuda-over-http).
    With `--allow-agent` or an explicit `--permission-ceiling`, requests cannot
    override the operator's workspace, workspace kind, Docker host/image,
    agent directory, or MCP config (`serve.launch_override_refused`). They may
    repeat the configured values.

=== "mcp list"

    `garuda mcp list [--workspace DIR] [--mcp-config PATH] [--no-connect]`
    shows the resolved config files and each server's tools. `--no-connect`
    lists servers without starting them. Untrusted project servers are listed
    but never started. A malformed required entry refuses with
    `mcp.config_invalid` (exit 2), the same named error `garuda run` gives.

=== "mcp trust"

    `garuda mcp trust [NAME]... [--workspace DIR] [--mcp-config PATH] [--yes]` shows each untrusted
    project MCP server, what it would run or contact, and asks before trusting
    it. Without a terminal it refuses unless you pass `--yes`.

=== "recipe run"

    `garuda recipe run FILE [--param KEY=VALUE]...` runs a recipe. It takes the
    model, workspace, `--agents-dir`, and `--mcp-config` flags. An invalid
    recipe, step agent or parameter refuses before any step runs with a typed
    `recipe.*` error (exit 2). See
    [Run a multi-step recipe](../use-cases/automate.md#run-a-multi-step-recipe).

=== "recovery"

    The `enable`, `disable`, `status`, and `tick` forms of `garuda recovery`,
    plus `garuda recovery cancel FLOW_ID`, manage quota continuation for
    eligible Codex-backed sequential CLI flows. Every subcommand accepts
    `--root PATH`, but that flag selects the private store for that invocation
    only. It does not change where later `flow run` commands enroll.

    To use a custom store for both automatic enrollment and scheduler controls,
    export the operator setting before enabling recovery and before starting
    covered flows:

    ```bash
    export GARUDA_RECOVERY_ROOT=/srv/garuda/private-quota-recovery
    garuda recovery enable
    garuda flow run plan-build-review -t "Add bounded retry handling"
    ```

    The installed wrapper preserves `GARUDA_RECOVERY_ROOT` and also passes the
    same absolute root to its tick. A one-off command such as `garuda recovery
    status --root PATH` inspects only that store; it does not persist the choice
    for flow enrollment.

    `enable` records the current Python environment's absolute entry point and
    the absolute Codex executable, then installs one user-cron job at minute 27
    each hour. It enrolls only future flows; it does not adopt old unfinished
    work. `status` and `tick` emit JSON.
    A tick dispatches at most one flow and requires a fresh, same-account
    observation from the verified Codex `0.159.3` or `0.163.0` interface, with
    every reported quota window below exhaustion. `cancel` affects only a
    pending continuation; `garuda sessions cancel FLOW_ID` reaches the same
    cancellation path. `disable` prevents future automatic dispatch and removes
    the cron entry, but neither command stops an already dispatched flow.

    Missing or temporarily unavailable quota evidence remains
    `waiting-for-quota`, records the reason and next check, and is checked again.
    The resumed flow rechecks quota after the dispatch claim, so quota consumed
    in that race returns to waiting rather than becoming permanently blocked.
    Changed account/version identity, configuration or source identity,
    workspace, or receipts blocks continuation. With recovery enabled,
    owned/check-protected/dashboard flows and parallel flows project an explicit
    `unsupported` state and reason.

    See [Continue quota-stopped Codex and Claude flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows)
    for installation lifetime, continuation guarantees, visibility, and the
    unsupported flow types.

## ACP runs and handoffs

`garuda run --runtime <id>` starts a trusted ACP catalog entry. A handoff without
`--confirm` is a preview; a confirmed handoff transfers session ownership.

Without `--json`, an ACP run prints readable lines: the agent's streamed reply
joined into text per turn, `[thought]` summaries, one `[tool] <title> (<kind>,
<status>)` line per tool call and one per status update, `[diff] <path> (+N -M)`
for each file edit, a `[plan] N steps: 1 done, 1 in progress, … - <step>`
summary per plan update (counts by status plus the in-progress step's text,
bounded), and `[approval]`, `[usage]`, `[lifecycle]` and `[error]` lines. A
`[lifecycle]` line ends with the runtime's `detail` on one bounded line when it
gives one; the task text on `started` is not echoed. Tool output and diff text
are never printed there, and internal updates (prompt digests, available
commands, session info) are omitted. `--json` prints every normalized event in
full, diff text and tool output included; a plan event there carries the same
bounded `plan` summary (counts and the current step), not the full entries. The
persisted session events are the same either way.

ACP completion means the harness ended its turn, not that Garuda verified the
result. See [External harnesses](../guides/external-harnesses.md) for discovery,
authentication, approvals, transaction ordering, failure behavior, recovery,
reclaim, and support bundles.

## Paired dual-model reports

`garuda eval dual-model report` is an offline, read-only command. Supply:

- an exact task-mix manifest;
- one `--baseline TASK=SESSION` and one `--candidate TASK=SESSION` for every
  task;
- pinned `--model-version` values, `--price-source`, `--prompt-revision`, and
  `--output`.

It refuses incomplete or non-terminal input sessions, external-harness (ACP)
sessions, and existing output unless
`--overwrite` is set. It doesn't launch a model or read provider credentials.
Add `--require-passing-gates` when a valid report with failed rollout gates must
exit non-zero, and `--evidence-scores FILE` to include independent quality
scores (JSON). See [dual-model evaluation](../evaluation/dual-model-routing.md)
for the manifest and a full example.


## Starters

`plan-change --goal TEXT` and `plan-feedback --feedback TEXT` run the packaged
`plan-only` flow. They accept requirements, exclusions (`--exclude`), constraints,
and repeated `--source` references. Feedback also accepts `--current` and
`--desired`. `build-review --goal TEXT` runs `plan-build-review`; its `--variant pair` requires an explicit `--plan-artifact FLOW:STEP:ATTEMPT`. Feedback can use the
same reference. Full validated plans and earlier approved constraints are
included in the actual task; neither preview nor result reading starts work.

```bash
garuda starter run plan-change --goal "Explain reconnect status" --constraints "Keep retry behavior" --workspace . --preview
garuda starter run plan-feedback --feedback "Explain the unavailable state" --workspace . --preview
garuda starter run build-review --goal "Add reconnect status" --workspace . --preview
garuda starter run run-with-role --role coder --goal "Add reconnect status" --check "pytest -q" --workspace . --preview
garuda starter run ask-role --question "Where is reconnect behavior defined?" --workspace . --preview
```

`run-with-role --goal TEXT` defaults to the configured coder and accepts `--role`,
`--name`, `--isolation shared|worktree|auto`, `--bg`, and repeated `--check`.
It uses existing native/ACP execution, capacity, background queue, worktree, and
acceptance owners. A worktree starts from committed source history; uncommitted
source edits are retained in the source checkout. `ask-role --question TEXT`
defaults to the reviewer, uses the existing no-edits guard in the live checkout,
and accepts `--role`, `--name`, and repeated `--source` references. Output withheld
by that guard stays withheld in the result. Use an idle checkout for questions.

File sources are regular, non-symlink repository-relative paths (optionally
`#section`); session sources use `session:NAME` or `session-id:FULL_ID`.
Cross-project briefs require the explicit
`--allow-cross-project-context` flag; full-plan handoffs remain same-project.
Files are named context references with digests: supplied context does not prove
that a runtime read a file. `--preview` performs no process, model, network,
admission, or store write. Start recompiles and revalidates before dispatch. Background workers revalidate
again after waiting for capacity, using the recorded explicit context grant.
The packaged flow starters do not accept a check option. `build-review` automatically selects
authorized configured checks; planning starters select none. The equivalent
`garuda flow run` command accepts repeated `--check` arguments.

`run-flow --flow NAME --goal TEXT` runs any flow `garuda flow list` shows: a
packaged flow, one from your user `garuda.yaml`, or one from the project's
`garuda.yaml`. The preview names where the flow is defined
(`provenance.flow_origin`: source, file, and whether the project file is
trusted), and a project flow adds the warning `flow.project_source`: review its
steps before starting. Untrusted project checks stay withheld. Its roles must be
yours: a role whose harness, model, agent, harness mode or effort the project
file chose refuses (`starter.project_role`). It is reachable by id but is not one of the five listed starters, so
`starter list` and `starter show` leave it out. It accepts repeated `--source` and
`--check`; like `build-review`, it runs the effective checks at flow
finalization (Linux only). Its preview adds a `pipeline`: each step's roles with
their runtime, model, effort and effective permission, inputs, outputs, review,
retries, limits, `long_run` and the owned one-hour backstop for a step without a
deadline. The equivalent command is `garuda flow run NAME --task TASK --check …`
with the same compiled task (the starter brief and the framed task field), so
every step receives the same prompt. A dashboard start of any flow starter also
refuses a non-shared `isolation` (`starter.isolation_unsupported`), parallel
groups (`starter.parallel_ownership_unavailable`) and step retries in a checked
flow (`flow.retries_unsupported`); step retries without checks run as
`garuda flow run` runs them. A `long_run` step on a non-ACP role refuses
everywhere (`flow.long_run_unsupported`).

```bash
garuda starter run run-flow --flow plan-only --goal "Explain reconnect status" --workspace . --preview
```

JSON runs put runtime progress on stderr and one result document on stdout.
Results separate stored process/work/outcome, review and its independence policy,
and verification. A review is not an acceptance receipt. Check-enabled flows
include candidate-bound receipts on Linux. No checks leave verification
`unavailable`; an unsupported supervisor refuses checked-flow admission. Role runs include their existing inline acceptance receipts. Missing or
disagreeing receipt evidence remains unknown; the recorded execution outcome
stays separate. This is historical evidence, without a current workspace probe.
Stored summaries may be clipped by the existing session owner; validated plan
artifacts are shown in full after redaction. Artifact validation describes
historical bytes, without probing the current workspace or active process.
Use a full session ID, or a project session name with `--workspace DIR`.
Coverage concerns the selected session only. Missing or damaged records and a
limited page remain incomplete and offer inspection rather than an all-clear.
An implement-plan command is offered only after the existing handoff owner
validates the producer; invoking it remains an explicit user action.

`garuda starter example reconnect DIR` creates the installed retry-client project
in a new directory outside existing repositories, without symlinked parents.
It refuses existing targets, initializes and commits local Git, and installs no
dependencies or harnesses. Run `python -m pytest` there. See
[Ready-to-use workflows](../use-cases/workflows.md) for all five journeys.

Static readiness also checks that a read-only ACP role has a configured
confinement image and a Docker executable. This performs no Docker probe;
runtime preflight must still prove confinement, and refusal is a typed error.
