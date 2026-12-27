# Workflow configuration

Find every workflow key of `garuda.yaml` in one place, with what it does and where it is explained.

Roles, flows and checks live in `garuda.yaml`. This page lists every
workflow-related key in one place, with what it does and the page that
explains it. Types, defaults and ranges for every key are in the
[Configuration reference](../reference/configuration.md).

Use it as a map when you write or review a `garuda.yaml`.

## Quick example

A complete user file: two roles on Claude Code, one reviewed flow in its own
worktree, and a test command as the check. Save it as `~/.agent/garuda.yaml`:

```yaml title="garuda.yaml"
version: 1
defaults: {role: coder}
harnesses:
  claude: {allowed_models: [opus, sonnet], max_parallel: 2}
roles:
  coder:    {harness: claude, model_id: sonnet, permissions: auto,
             approvals: {allow: ["python -m pytest*"]}}
  reviewer: {harness: claude, model_id: opus, permissions: smart, harness_mode: default}
flows:
  reviewed-build:
    isolation: worktree
    limits: {deadline_min: 240, silence_min: 30}
    steps:
      - {id: build, role: coder, outputs: [patch], review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
checks:
  - python -m pytest -q
check_limits: {timeout_sec: 1800}
approvals: {park_timeout_sec: 600}
sessions: {keep_days: 30}
```

```bash
garuda config check
garuda config show --json
```

`config check` validates every layer without starting anything;
`config show --json` prints the effective configuration and where each value
came from.

## Where the file lives

- The **user** file is `~/.agent/garuda.yaml`, next to your `settings.yaml`.
  It is trusted.
- A **project** file `garuda.yaml` at the repository root may add checks and
  flows and narrow your roles. What it would *run* (its checks, a native model
  string) waits for `garuda config trust`.
- `garuda init` proposes a user file; `garuda init --flows NAME,...` adds the
  roles and user-only opt-in settings (`approvals.signoff_steps`,
  `approvals.parallel_edits`) those packaged flows need
  ([details](roles.md#roles-and-opt-in-settings-for-packaged-flows));
  `garuda init --project` proposes a project file with checks from marker files.

Nothing needs the file: without it, `garuda run` works as before and only the
packaged flows exist (with no roles to run them).

## How layers combine

Layers apply in order: package default, user file, project file, command line.

- A role or flow with the same name **replaces** the whole definition below it.
- Permission ceilings and consult limits **intersect**: the stricter wins.
- Checks **accumulate**; an identical check is listed once.
- `harnesses`, `sessions.keep_days`, `fallback` chains, `consult` grants and a
  role's `approvals.allow` are **yours only**: a project file may keep a
  subset or remove them, never add (`config.project_widening`).
- `check_limits` and `approvals.park_timeout_sec` may only be **lowered** by a
  project file.
- `approvals.signoff_steps` (off by default) turns on
  [sign-off steps](defining-flows.md#sign-off-steps). A project file may turn
  it off, never on.
- `approvals.parallel_edits` (off by default) turns on
  [parallel editing](defining-flows.md#parallel-editing), a delegate step with
  `mode: edit`. A project file may turn it off, never on.
- `approvals.owned_delegate` (off by default) lets a
  [checked flow](checked-flows.md#delegate-steps-in-a-checked-flow) run a
  delegate step, such as the packaged `research` or `split-build-review` (which
  also needs `approvals.parallel_edits`), and a
  [dashboard start](../guides/web-dashboard.md#flows) run one too (an editing
  step still needs `approvals.parallel_edits`). A project file may turn it off,
  never on.
- `approvals.owned_shapes` (off by default) lets a
  [checked flow](checked-flows.md#retries-parallel-groups-and-branching) run
  step `retries`, from a terminal or a dashboard start, each attempt in its own
  supervised worker, and run a [parallel group](checked-flows.md#parallel-groups)
  (also from an unchecked dashboard start), each member in its own read-only
  supervised worker. It also lets them run a flow whose steps use
  [`on_result`](checked-flows.md#branching), each visit in its own supervised
  worker; a flow with a check step stays refused. A project file may turn it
  off, never on.
- `approvals.confined_copies` (off by default, Linux with Landlock and
  unprivileged user namespaces) locks each
  session of such an editing delegate step to its own copy of the workspace:
  it can write only there, so it cannot change another worker's copy or
  Garuda's records ([locked copies](checked-flows.md#lock-each-copy-to-its-session)).
  A host that cannot lock them refuses the flow before anything starts. A
  project file may turn it off (`approvals: {confined_copies: false}`), never
  on.
- `--runtime`, `--model` or `--resume … --as` skips an implicit
  `defaults.role`.

The file is strict. Unknown or duplicate keys, YAML tags, values out of range
and a `settings.yaml` key such as `routing` (`config.conflict`) are refused
with the full path of the value before anything starts. A `version` other than
`1` is `config.unsupported_version`.

## Top-level keys

| Key | What it holds | Explained in | Reference |
|---|---|---|---|
| `version` | Always `1` | This page | [version](../reference/configuration.md#version) |
| `defaults.role` | The role `garuda run` uses without `--role` | [Roles](roles.md#run-a-single-task-as-a-role) | [defaults](../reference/configuration.md#defaults) |
| `harnesses` | Per-harness settings: allowed models, parallel runs, confinement, startup timeout | [Harnesses](#harnesses) | [harnesses](../reference/configuration.md#harnesses) |
| `roles` | Named jobs: harness, model, effort, permissions | [Roles](roles.md) | [roles](../reference/configuration.md#roles) |
| `flows` | Named lists of steps | [Defining a flow](defining-flows.md) | [flows](../reference/configuration.md#flows) |
| `checks` | Acceptance commands for runs and flows | [Checked flows](checked-flows.md#check-entries) | [checks](../reference/configuration.md#checks) |
| `check_limits` | Time limits for checks | [Checked flows](checked-flows.md#check-time-limits) | [check_limits](../reference/configuration.md#check_limits) |
| `consults` | Limits on one role asking another | [Roles](roles.md#consults) | [consults](../reference/configuration.md#consults) |
| `sessions` | Default isolation for `garuda run`, checkpoint retention | [Long-running steps](long-running-steps.md#worktree-isolation-and-checkpoints) | [sessions](../reference/configuration.md#sessions) |
| `approvals` | How long a parked approval waits, and the opt-in switches `signoff_steps`, `parallel_edits`, `owned_delegate`, `owned_shapes` and `confined_copies` ([How layers combine](#how-layers-combine)) | [Run, watch and resume](run-watch-resume.md#approvals) | [approvals](../reference/configuration.md#approvals) |

## Role keys

| Key | What it does | Explained in |
|---|---|---|
| `harness`, `model_id`, `effort` | Who does the work, with which exact model and effort | [Role keys](roles.md#role-keys) |
| `permissions`, `write_policy` | The ceiling, and whether the role may change the workspace | [Role keys](roles.md#role-keys), [Read-only roles](roles.md#read-only-roles-run-in-docker) |
| `harness_mode` | The harness's own permission mode | [A role's harness mode](roles.md#a-roles-harness-mode) |
| `agent` (`profile`) | An agent definition to run under | [A role's agent](roles.md#a-roles-agent) |
| `fallback` | Harnesses to try before the run starts | [Fallbacks](roles.md#fallbacks) |
| `approvals.allow` | Shell commands an unattended flow step may run | [Commands a flow step may run](roles.md#commands-a-flow-step-may-run-without-you) |
| `consult` | Roles this role may ask | [Consults](roles.md#consults) |
| `description` | Free text | |

## Flow and step keys

| Key | Where | What it does | Explained in |
|---|---|---|---|
| `description` | flow | Shown in `garuda flow list` and the dashboard | [Defining a flow](defining-flows.md) |
| `isolation` | flow | `shared` or `worktree` | [Isolation](defining-flows.md#isolation-shared-or-worktree) |
| `infra_wait` | flow | `true` waits out network, provider and harness-crash failures; default from `flows.protections`, else off | [Infrastructure failures](recovery.md#infrastructure-failures-network-provider-harness-exit) |
| `steps` | flow | 1 to 32 steps | [Steps](defining-flows.md#steps) |
| `id` | step | The step's name | [Steps](defining-flows.md#steps) |
| `role` / `parallel` | step | One role, or a group of read-only reviewers | [Parallel groups](defining-flows.md#parallel-groups) |
| `delegate` (`lead`, `worker`, `citer`, `mode`, `max_workers`, `max_rounds`) | step | A lead role hands tasks to parallel workers: web research, or editing with `mode: edit` (needs `approvals.parallel_edits`) | [Delegate steps](defining-flows.md#delegate-steps), [Parallel editing](defining-flows.md#parallel-editing) |
| `orchestrate` (`lead`, `agents`, `max_rounds`, `max_parallel`) | step | A lead agent splits the task and hands the parts to the agents you list; needs `flows.orchestrate` in `settings.yaml` | [Dynamic workflows](orchestrate.md) |
| `signoff` (`artifact`, `timeout_min`, `max_rounds`) | step | Wait for a person to approve an artifact; needs `approvals.signoff_steps` | [Sign-off steps](defining-flows.md#sign-off-steps) |
| `check` (`run`, `cwd`, `env`, `timeout_min`) | step | Run a command with no agent and branch on pass or fail; needs `flows.branching` and `flows.check_steps` in `settings.yaml` | [Check steps](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail) |
| `requirements_gate` | step (a parallel group that reads a plan) | `true` stops the flow when a plan requirement is unmet in the group's combined requirements table (off by default) | [Combined requirements](defining-flows.md#combined-requirements) |
| `inputs` / `outputs` | step | Typed artifacts in and out; `{type, from}` names a producer | [Artifacts](defining-flows.md#artifacts-inputs-and-outputs) |
| `write_policy` | step | `no-edits` makes the step read-only | [Read-only steps](defining-flows.md#read-only-steps) |
| `prompt` | step | The step's own instructions | [The step prompt key](prompting.md#the-step-prompt-key) |
| `review` (`by`, `max_rounds`, `gate`, `independent`, `verify_reported_model`) | step | A review loop with the last step | [Review loops](defining-flows.md#review-loops) |
| `retries` | step | Extra attempts on failure | [Retries](defining-flows.md#retries) |
| `on_result` | step | `{RESULT: STEP_ID}`: the step to run next on `done` or a step's own failure; needs `flows.branching` in `settings.yaml` | [Branch on a step result](defining-flows.md#branch-on-a-step-result) |
| `max_hops` | step | 1 to 10: how many times a routing step's routes may be taken | [Branch on a step result](defining-flows.md#branch-on-a-step-result) |
| `repeat_watch` | flow or role step | `true` or `false`: end an ACP step that repeats one failing tool call; default from `flows.protections` | [Protections](defining-flows.md#protections-flowsprotections) |
| `limits` (`deadline_min`, `silence_min`, `tool_silence_min`) | flow or step | Deadline and silence watchdog | [Step limits](long-running-steps.md#step-limits) |
| `long_run` (`max_hours`, `session_turns`, `session_hours`, `max_turns`, `no_progress_turns`) | flow or step | A multi-turn loop for one step | [Long steps](long-running-steps.md#long-steps-the-turn-loop) |

`limits` and `long_run` on a flow are the default for every step; a step's own
keys override them key by key, and the combined values are checked again.

## Harnesses

`harnesses.<id>` holds settings for one harness, user file only:

| Key | What it does |
|---|---|
| `allowed_models` | Every role and fallback `model_id` for this harness must be in the list |
| `max_parallel` | 1 to 64 runs of this harness at once |
| `confinement` (`image`, `command`, `mounts`) | The Docker image read-only roles run in ([Read-only roles](roles.md#read-only-roles-run-in-docker)) |
| `readonly_without_docker` | `copy` lets read-only flow steps on Claude Code or Codex run on a throwaway copy when no image is set: separated, not confined ([the separated tier](roles.md#read-only-steps-without-docker-the-separated-tier)) |
| `handshake_timeout_sec` | 5 to 600 seconds (default 30) to wait for the harness's startup calls. Raise it when runs fail with `initialize exceeded its 30s deadline` |

## Trust a project file

A project file can narrow your roles without asking. It cannot make Garuda run
something it chose (its `checks`, or a model string for `harness: native`)
until you trust it:

```bash
garuda config trust
```

It shows exactly what the file would run and asks. Trust covers those exact
bytes in that repository; any change needs trust again, a symlinked
`garuda.yaml` is refused, and a headless run never creates trust. Until then
those values are ignored and runs say so (`config.project_untrusted`). A role
a project adds may not ask for more than `agents.project_ceiling` in
`settings.yaml` (default `smart`).

## Migrate from settings.yaml

```bash
garuda config migrate
garuda config migrate --write
```

`config migrate` previews the user `garuda.yaml` that carries what
`settings.yaml` already says (trusted runtimes as `harnesses`, `capacity` as
`max_parallel`). `--write` applies it and keeps a backup of an existing file.
It never removes anything from `settings.yaml`, and running it twice changes
nothing. A `settings.yaml` it cannot read (invalid YAML, not a mapping, or
`runtimes` that is not a list) is refused as `config.invalid` with exit 2, and
nothing is written.

## Validate a file

```bash
garuda config check
garuda config check --probe
garuda config show --flow reviewed-build
garuda flow list
```

`config check` loads every layer and checks each role; `--probe` asks each
external harness what it offers ([Check roles before a run](roles.md#check-roles-before-a-run)).
`flow list` shows every flow you can run and any role it needs that you have
not defined.

## With the native harness

Every key here applies to native roles too, except those marked *ACP only* in
the reference: `harness_mode`, `approvals`, `limits.silence_min`,
`limits.tool_silence_min` and `long_run` (a flow-level `long_run` skips native
steps; a step-level one refuses at start with `flow.long_run_unsupported`). A
native role's `model_id` is a provider model string. See
[The native harness](../harness/index.md).

## Limits and gotchas

- A flow in a later layer replaces an earlier one whole; there is no per-key
  merge of flows.
- Editing a flow changes its digest, and a checked flow refuses to resume
  after its definition changed.
- Settings for the native harness (models, MCP, hooks, routing) belong in
  `settings.yaml`, not here.

## Next steps

<div class="grid cards" markdown>

-   :material-hammer-wrench: **Build your own workflow**

    ---

    Write a `garuda.yaml` step by step and validate it offline.

    [:octicons-arrow-right-24: Build one](build-your-own.md)

-   :material-account-group: **Roles**

    ---

    Every role key, harness modes, fallbacks and allowed commands.

    [:octicons-arrow-right-24: Roles](roles.md)

-   :material-file-tree: **Defining a flow**

    ---

    Every flow and step key, with examples.

    [:octicons-arrow-right-24: Flow reference](defining-flows.md)

-   :material-book-open-variant: **Configuration reference**

    ---

    Type, default and range of every key.

    [:octicons-arrow-right-24: Reference](../reference/configuration.md)

</div>

## See also

- [Configuration reference](../reference/configuration.md): every key with
  type, default and range.
- [CLI reference](../reference/cli.md#garuda-config-show): `garuda config`.
- [Roles](roles.md), [Defining a flow](defining-flows.md),
  [Checked flows](checked-flows.md).
