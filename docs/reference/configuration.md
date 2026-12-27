# Configuration reference

Every key that `garuda.yaml` and `settings.yaml` accept, with its type, default and allowed values.

Garuda reads two kinds of file. `garuda.yaml` holds roles, flows and checks:
what runs and in which order. `settings.yaml` holds models, hooks and the
opt-in switches for your machine.

| File | Where | Holds |
|---|---|---|
| User `garuda.yaml` | `~/.agent/garuda.yaml` (next to your global settings; the folder of `GARUDA_GLOBAL_SETTINGS` when that is set) | Your harnesses, roles, flows, checks and limits |
| Project `garuda.yaml` | The project root, which is the Git checkout root (a linked worktree maps to its main repository's root, and a folder outside Git is its own root) | Project roles, flows and checks; it can only narrow what your file allows |
| Global `settings.yaml` | `~/.agent/settings.yaml` (or the path in `GARUDA_GLOBAL_SETTINGS`) | Models, routing, hooks, capacity and opt-in switches ([list](#settingsyaml-keys-at-a-glance)) |
| Project `settings.yaml` | `.agent/settings.yaml` in the project | Project defaults; it cannot turn on anything that runs code |

A project file's checks and native model strings apply only after
`garuda config trust` covers its exact bytes. `garuda init` proposes a user
file (`--project` proposes the project's checks), `garuda config show` prints
the effective configuration and where each value came from, and
`garuda config check` checks every role and fallback before a run.

Keys of `~/.agent/settings.yaml` (models, routing, runtimes, `capacity`,
`agents.project_ceiling` and the rest) are listed under
[settings.yaml keys at a glance](#settingsyaml-keys-at-a-glance); where each file
lives is in [Where settings live](../harness/index.md#where-settings-live). For the
narrative explanation of roles and flows, see
[Roles and flows: garuda.yaml](../workflows/configuration.md)
and [Workflows](../workflows/index.md).

A native agent's own budgets (`limits.max_turns`, `limits.deadline_sec`, and
the stuck-run limits `limits.repeat_failure_steer_after`,
`limits.repeat_failure_block_after`, `limits.repeat_failure_stop_after` and
`limits.no_tool_stop_after`) are not `garuda.yaml` keys: they live in the
[agent definition](../harness/agent-definitions.md) a role names with
`roles.<name>.agent`.

## garuda.yaml at a glance

Ten top-level sections. Only `version` is required.

```text title="garuda.yaml sections"
garuda.yaml
├── version        required, always 1
├── defaults       role used when you pass no --role
├── harnesses      per harness: allowed models, parallel runs, confinement
├── roles          a job: harness + model + permissions (+ fallback, agent)
├── flows          a workflow: ordered steps run by roles
│   └── steps      role | parallel | delegate | signoff | check | orchestrate
├── checks         commands that verify a run or a checked flow
├── check_limits   time limits for checks
├── consults       limits for one role asking another
├── sessions       default isolation, checkpoint retention
└── approvals      approval timeout and opt-in flow features
```

| Section | What it sets | Jump to |
|---|---|---|
| `version` | The schema version | [version](#version) |
| `defaults` | The default role | [defaults](#defaults) |
| `harnesses` | Limits and confinement per harness | [harnesses](#harnesses) |
| `roles` | Harness, model, effort and permissions for one job | [roles](#roles) |
| `flows` | Steps, reviews, retries, limits and branches | [flows](#flows) |
| `checks` | Acceptance commands | [checks](#checks) |
| `check_limits` | Check timeouts | [check_limits](#check_limits) |
| `consults` | Consult limits | [consults](#consults) |
| `sessions` | Session isolation and retention | [sessions](#sessions) |
| `approvals` | Parked-approval timeout and opt-in step kinds | [approvals](#approvals) |

### A complete small example

A user file that touches every section but `checks`: three roles on two subscriptions and
one flow that plans, builds and reviews a small change such as "add a /health
endpoint". Save it as `~/.agent/garuda.yaml`, then check it without running
anything.

```yaml title="garuda.yaml"
version: 1

defaults:
  role: coder                     # used when you pass no --role

harnesses:
  claude:
    max_parallel: 2               # at most two Claude Code runs at once
  codex: {}

roles:
  planner:
    harness: claude
    model_id: sonnet
    permissions: smart
    harness_mode: default         # asks before every edit, so it cannot edit in a flow
    description: Writes the plan; never edits.
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: auto
    fallback:
      - {harness: claude, model_id: sonnet}
  reviewer:
    harness: claude
    model_id: opus
    permissions: smart
    harness_mode: default

flows:
  health-endpoint:
    description: Plan, build and review one small change.
    limits: {deadline_min: 120, silence_min: 30}
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch, summary]
        review: {by: reviewer, max_rounds: 2}
      - id: review
        role: reviewer
        inputs: [plan, patch]
        outputs: [review]

check_limits:
  timeout_sec: 1800

consults:
  max_per_session: 3

sessions:
  isolation: worktree
  keep_days: 30

approvals:
  park_timeout_sec: 900
```

```bash
garuda config check
garuda flow list
```

```text title="What you should see"
[not-checked] coder: codex gpt-6.2-sol — settable on a proven adapter; run with --probe to check what the installed harness offers
[not-checked] coder (fallback 1): claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
[not-checked] planner: claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
[not-checked] reviewer: claude opus — settable on a proven adapter; run with --probe to check what the installed harness offers
```

`garuda flow list` then shows `health-endpoint` with source `user` beside the
packaged flows. `not-checked` means the file is valid and nothing was launched;
`garuda config check --probe` starts each harness once to check the models it
offers.

The check also prints an `[advice]` line for the `review` step, which says it
may edit. That is expected here: the `planner` and `reviewer` roles stay
read-only because Claude Code asks before every edit and a flow denies what
nobody allowed. For a read-only role that Garuda enforces, see
[read-only roles](../workflows/roles.md#read-only-roles-run-in-docker).

On Linux you can also add your own checks, for example
`checks: ["python -m pytest -q"]`. A flow with configured checks does not start
on macOS (`flow.verification_unavailable`).

## Rules for the whole file

- **Strict parsing.** The file is safe YAML (no tags). Duplicate keys, unknown
  keys, wrong types and out-of-range values are refused before anything runs,
  with the full path of the value, for example `config.invalid:
  roles.coder.effort: must be one of minimal, low, medium, high`.
- **Names.** Harness ids, role names, flow names, step ids, `defaults.role`,
  `agent` and `profile` must match `[a-z0-9][a-z0-9_-]{0,47}`: lowercase
  letters, digits, `-` and `_`, starting with a letter or digit, at most 48
  characters.
- **No `authority` key.** Authority comes from which file a value was read
  from (`user-config` or `trusted-project`), so a key named `authority`
  anywhere is refused.
- **Layers.** Values combine as package default, then your file, then the
  project file, then the command line. A role or flow of the same name
  replaces the one below it, with the project narrowing rules given in each
  section.
- **Trust.** The project file is read once, without following symlinks (a
  symlinked `garuda.yaml` is refused). Until you trust its exact bytes, its
  `checks` and any `model_id` on a role whose harness resolves to `native` are
  withheld (`config.project_untrusted`); everything else in it still applies.
  Any change to the file needs trust again, and a headless run cannot grant it.
- **Error codes.** `config.invalid` (bad value or reference),
  `config.conflict` (a `settings.yaml` key in this file, your `max_parallel` that
  disagrees with `capacity`, or a CLI flag that contradicts the selected role),
  `config.unsupported_version`, `config.project_widening` (a project tried to
  add or raise something only you may set) and `config.project_untrusted`.
- **Native harness.** Keys marked *Native harness only* matter only when a role runs
  on Garuda's own model loop (`harness: native`), which needs a provider API
  key. Keys marked *ACP only* apply only to external harnesses.

## version

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `version` | integer | required | `1` | The schema version. Every file needs it, including one that sets nothing else; an empty file or any other value is refused with `config.unsupported_version`. |

```yaml
version: 1
```

## defaults

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `defaults` | mapping | none | `role` | Run defaults. `defaults: {}` is allowed and sets nothing. |
| `defaults.role` | name | none | a role defined in any layer | The role a run (and the `run-with-role` starter) uses when you pass no `--role`. The nearest file wins (project over user). Skipped when you pass `--runtime`, `--model` or `--resume … --as`. A name that matches no role after layering is `config.invalid`. |

```yaml
version: 1
defaults:
  role: coder
roles:
  coder: {harness: claude}
```

## harnesses

Settings for each harness (runtime) by id: `native`, a built-in ACP harness
(`claude`, `codex`, `cursor`, `opencode`, `pi`, `goose`, `omp`) or a
`runtimes:` id from `settings.yaml`. The whole section is **user-only**: a
project file may only narrow an entry your file already has, and naming any
other id is `config.project_widening`.

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `harnesses` | mapping | none | harness id to settings | User-only; a project may narrow existing entries only. |
| `harnesses.<id>` | mapping or null | none | `allowed_models`, `max_parallel`, `confinement`, `handshake_timeout_sec`, `readonly_without_docker` | One harness's settings; an empty entry (`claude:` or `claude: {}`) is allowed and sets nothing. |
| `harnesses.<id>.allowed_models` | list of strings | unset (any model) | exact model ids | Every `model_id` on a role or fallback entry for this harness must be in the list (`config.invalid` at load, `role.model_not_allowed` at run). A project may replace the list with a subset of yours. |
| `harnesses.<id>.max_parallel` | integer | unset (no ceiling) | 1 to 64 | How many runs of this harness may be active at once. `capacity.<id>` in `settings.yaml` wins when set and must agree (`config.conflict` otherwise). Capacity reads only your file; a project value keeps the lower of the two (or of it and `capacity`) in the resolved view, never conflicts, and does not change capacity. |
| `harnesses.<id>.confinement` | mapping | unset | `image`, `command`, `mounts` | *ACP only.* The Docker container for read-only runs of this harness and for consults it answers. User-only (`config.project_widening` from a project). Without it a read-only ACP run refuses with `workspace.readonly_unenforced`. |
| `harnesses.<id>.confinement.image` | string | required when `confinement` is set | a Docker image | The image that holds the harness, installed and logged in by you; Garuda passes no host credential in. |
| `harnesses.<id>.confinement.command` | list of strings | the harness manifest's command | an argv list | The command that starts the ACP adapter inside the image. |
| `harnesses.<id>.confinement.mounts` | list of strings | none | absolute host paths | Extra host paths mounted read-only. At launch Garuda refuses your home folder, a hidden folder in it, a Docker socket, and any path that overlaps the workspace. |
| `harnesses.<id>.readonly_without_docker` | string | unset | `copy` | *ACP only, Claude Code and Codex.* Opt in to the separated tier: with no `confinement` image, a read-only flow step or parallel member runs on the host against a throwaway copy of the workspace snapshot, in the harness's read-only mode with every ask denied (on Claude Code, also with its write and shell tools removed), and the workspace is compared afterwards. Separation, not confinement; labelled `separated`. No effect with an image; checked and dashboard-started flows still require Docker. User-only (`config.project_widening` from a project). See [the separated tier](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier). |
| `harnesses.<id>.handshake_timeout_sec` | integer | 30 | 5 to 600 | *ACP only.* How long Garuda waits for the harness's startup calls (`initialize`, `session/new`, `session/load`, setting options). User-only, and read from your file only. |

```yaml
version: 1
harnesses:
  claude:
    allowed_models: [sonnet, haiku]
    max_parallel: 2
    handshake_timeout_sec: 90
    confinement:
      image: my-claude-acp:latest
      command: [claude-agent-acp]
      mounts: [/opt/tools]
  codex:
    max_parallel: 1
```

See [Harness startup timeout](../workflows/configuration.md#harnesses),
[Runtime capacity](../features/usage-and-limits.md#runtime-capacity) and
[Read-only external harnesses run in Docker](../workflows/roles.md#read-only-roles-run-in-docker).

## roles

A role names the harness, exact model and limits for one job. When a project
file defines a role you also define, the project's definition replaces yours
with these narrowing rules: `permissions` becomes the stricter of the two, your
`write_policy: no-edits` stays, and your `fallback`, `consult` and
`approvals` are kept unless the project repeats them as a subset. A role only
the project defines may not set `fallback`, `consult` or a non-empty
`approvals.allow`, and its `permissions` may not exceed
`agents.project_ceiling` in `settings.yaml` (default `smart`).

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `roles` | mapping | none | role name to role | The roles runs and flow steps can use. |
| `roles.<name>` | mapping | none | the keys below | One role; a project role of the same name replaces yours, narrowed as above. |
| `roles.<name>.harness` | name | required | `native`, a built-in ACP harness id, or a `runtimes:` id or alias from `settings.yaml` | The runtime the role runs on. `native` is Garuda's own model loop (*Native harness only*: needs a provider API key or a local model alias with `api_base`). An unknown or disabled harness refuses when the role is used. |
| `roles.<name>.model_id` | string | the harness's own default (for `native`, your configured model) | an exact model id, used as written | On `native`, a provider model string or a `settings.yaml` model alias, which a project file may set only once trusted; a string equal to an alias's `model` uses that alias's `api_base` ([local models](../harness/models.md#use-a-local-model)). On an ACP harness it is set with `session/set_config_option` on a proven adapter version, and the agent must offer the exact id. Must be in `harnesses.<id>.allowed_models` when that is set. |
| `roles.<name>.effort` | string | the harness's or model's default | `minimal`, `low`, `medium`, `high` | Reasoning effort. Native runs use it as `--reasoning-effort`; ACP runs set it only on a proven adapter version. |
| `roles.<name>.permissions` | string | unset (the run's own mode; an ACP run with no role setting may do at most `smart`) | `readonly`, `smart`, `auto`, `yolo` (most to least restrictive) | The role's permission ceiling; the stricter of it and the run's own mode applies. Layers intersect. `readonly` on an ACP harness needs `confinement`. |
| `roles.<name>.write_policy` | string | `edits` | `edits`, `no-edits` | `no-edits` asks the role not to change the workspace and is checked afterwards; on an ACP harness it needs `confinement`. A project cannot relax your `no-edits`. |
| `roles.<name>.agent` | name | none (native runs use the packaged `build` agent) | an agent definition name | The [agent definition](../harness/agent-definitions.md) the role runs under; its digest becomes part of the role's identity. |
| `roles.<name>.profile` | name | none | an agent definition name | Older spelling of `agent`. Naming two different agents in `agent` and `profile` is `config.conflict`. |
| `roles.<name>.description` | string | none | non-empty text | Free text for people. It is part of the role definition, so changing it changes the role's digest. |
| `roles.<name>.harness_mode` | string | the mode the role's permissions select on `claude` and `codex`; elsewhere the agent's own | the harness's mode names, for example `default`, `plan`, `acceptEdits`, `auto`, `bypassPermissions` (claude) or `read-only`, `workspace-write`, `agent`, `agent-full-access` (codex) | *ACP only.* The harness's own permission mode. Only checked as a non-empty string at load; at run an unknown mode is `role.mode_unknown` and one above the permissions is `role.mode_exceeds_permissions`. `--harness-mode` overrides it, and fallback entries do not inherit it. |
| `roles.<name>.fallback` | list of mappings | none | entries with `harness` and `model_id` | Harnesses to try, in order, before the run starts, when the role's own harness is missing, logged out, out of quota or no longer offers the model. User-only: a project may only remove entries, keeping the order. An entry keeps the role's effort, permissions, write policy and agent. |
| `roles.<name>.fallback[].harness` | name | required | a harness id, as for `harness` | The fallback entry's harness. |
| `roles.<name>.fallback[].model_id` | string | the harness's own default | an exact model id | The fallback entry's model; must be in that harness's `allowed_models` when set. |
| `roles.<name>.consult` | list of names | none | other role names, no duplicates | *Native harness only* in practice: the roles this role may ask one question each through the `consult` tool. External askers are not offered the tool today (`consult.transport_unsupported`), and flow steps attach no consult host. A role cannot consult itself, and every name must be a role. User-only: a project may keep a subset. |
| `roles.<name>.approvals` | mapping | none | `allow` | *ACP only.* Approval settings for unattended flow steps of this role. |
| `roles.<name>.approvals.allow` | list of strings | required when `approvals` is set | at most 32 distinct shell-glob patterns, each at most 200 characters, starting with a literal program name, with no semicolon, ampersand, pipe, backtick, dollar sign, `>`, `<`, parenthesis, backslash or line break | Shell commands an editing flow step of this role may run without a person. `[]` allows nothing. User-only: a project may repeat a subset of your patterns or `[]`. Never used by no-edits or read-only steps, parallel groups or `garuda run`. |

```yaml
version: 1
harnesses:
  claude: {allowed_models: [sonnet, haiku]}
  codex: {}
roles:
  planner:
    harness: claude
    model_id: sonnet
    permissions: smart
    write_policy: no-edits
    description: Writes the plan; never edits.
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    effort: high
    permissions: auto
    harness_mode: agent
    agent: careful-coder
    fallback:
      - {harness: claude, model_id: sonnet}
    approvals:
      allow: ["python -m pytest*", "npm test"]
  reviewer:
    harness: claude
    model_id: haiku
    permissions: readonly
```

A project file that narrows those roles (valid only on top of the user file
above):

```yaml
version: 1
roles:
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: smart          # stricter than your auto, so smart applies
    fallback: []                # removes your fallback entries
    approvals: {allow: ["npm test"]}
```

Native roles that consult each other (both need a provider API key):

```yaml
version: 1
roles:
  coder: {harness: native, model_id: provider/model-a, consult: [planner]}
  planner: {harness: native, model_id: provider/model-b}
```

See [A role's harness mode](../workflows/roles.md#a-roles-harness-mode),
[Commands a flow step may run without you](../workflows/roles.md#commands-a-flow-step-may-run-without-you),
[A role's agent](../workflows/roles.md#a-roles-agent),
[Fallbacks](../workflows/roles.md#fallbacks) and
[Consults](../workflows/roles.md#consults).

## flows

A flow is a list of steps, each run as its own session by a role or a
parallel group of roles. A flow with the same name in a later layer replaces
the earlier one completely (there is no per-key narrowing). Every role a step
names must exist after layering. Steps pass typed artifacts: `plan`, `patch`,
`review`, `findings`, `notes`, `summary`.

`limits` and `long_run` may be set on the flow, as the default for every
step, and on a step; a step's keys override the flow's key by key, and the
combined values are checked again (for example, a step's `tool_silence_min`
may not be shorter than the flow's `silence_min`).

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `flows` | mapping | none | flow name to flow | Flows for `garuda flow run NAME`. |
| `flows.<name>` | mapping | none | `steps`, `description`, `limits`, `long_run`, `isolation`, `infra_wait`, `repeat_watch` | One flow; a later layer's flow of the same name replaces it whole. |
| `flows.<name>.description` | string | none | non-empty text | Shown in flow listings and on the dashboard. |
| `flows.<name>.isolation` | string | `shared` | `shared`, `worktree` | `worktree` runs the flow in its own Git worktree from your checkout's `HEAD`. `garuda flow run NAME --isolation MODE` overrides it for one run; dashboard starts refuse `worktree` (`flow.isolation_unsupported`). Leaving the key out keeps the flow's definition digest. |
| `flows.<name>.infra_wait` | boolean | `false` | `true`, `false` | `true` makes a step whose session failed on a network, provider or harness-crash error stop with the resumable `flow.infra_wait` instead of `flow.step_failed`; the `garuda flow run` or `garuda flow resume` process waits a bounded backoff (30 s, 2, 5, 10, then 15 min, at most 1 h in total) and runs the step again, without using its `retries`. Leaving the key out keeps today's behaviour (with [`flows.protections`](#flowsprotections-in-settingsyaml) on, it defaults to `true` for `garuda flow run`, its resume and the SDK, not for dashboard flows) and the flow's definition digest. See [Infrastructure failures](../workflows/recovery.md#infrastructure-failures-network-provider-harness-exit). |
| `flows.<name>.repeat_watch` | boolean | the value [`flows.protections`](#flowsprotections-in-settingsyaml) recorded for the flow | `true`, `false` | *ACP role steps only.* The repeated-failure watch: a turn in which one tool call failed 5 times with the same result is ended, the step gets one fresh harness session, then pauses with `flow.step_repeated_failure`. `false` turns it off under the switch; `true` turns it on without it. A step's own `repeat_watch` wins. Parallel groups and delegate steps are never watched. Leaving the key out keeps the flow's definition digest. See [A tool call that keeps failing](../workflows/long-running-steps.md#a-tool-call-that-keeps-failing). |
| `flows.<name>.limits` | mapping | none (no deadline and no silence watchdog; with [`flows.protections`](#flowsprotections-in-settingsyaml) on, a 30/120-minute silence watchdog on ACP steps) | at least one of `deadline_min`, `silence_min`, `tool_silence_min` | Default liveness limits for every step, in whole minutes. |
| `flows.<name>.limits.deadline_min` | integer | none | 1 to 10080 (7 days) | A step's wall-clock budget; it stops with `flow.step_deadline`. A native step stops at its next turn boundary. |
| `flows.<name>.limits.silence_min` | integer | none | 1 to 1440 | *ACP only.* How long the harness may send nothing while no tool call runs and no approval waits; it stops with `flow.step_silent`. |
| `flows.<name>.limits.tool_silence_min` | integer | 120, or `silence_min` if that is longer, when `silence_min` is set | 1 to 1440, not shorter than `silence_min` | *ACP only.* The silence limit while a tool call is running. |
| `flows.<name>.long_run` | mapping | none (one prompt per step) | `max_hours`, `session_turns`, `session_hours`, `max_turns`, `no_progress_turns`; `{}` takes every default | *ACP only.* Default turn loop for the flow's ACP steps; native steps skip it. |
| `flows.<name>.long_run.max_hours` | integer | 12 | 1 to 24 | The step's whole budget; also its deadline (the shorter of this and `limits.deadline_min`); stops with `flow.step_deadline`. |
| `flows.<name>.long_run.session_turns` | integer | 20 | 1 to 200 | Turns before Garuda starts a fresh harness session in the same step. |
| `flows.<name>.long_run.session_hours` | integer | 4, or `max_hours` if that is shorter | 1 to 24, not longer than `max_hours` (12 when unset) | Hours before Garuda starts a fresh harness session. A longer explicit value is refused at load. |
| `flows.<name>.long_run.max_turns` | integer | 200 | 1 to 1000 | The most turns the step sends; it pauses with `flow.step_max_turns`. |
| `flows.<name>.long_run.no_progress_turns` | integer | 3 | 1 to 50 | Turns without a measurable change before the step pauses (`flow.step_no_progress`). |
| `flows.<name>.steps` | list of mappings | required | 1 to 32 steps | The steps, run in order. A step cannot be a flow (a `flow` key is refused). |
| `flows.<name>.steps[].id` | name | `<role>-<N>` for a role step, `group-<N>` for a parallel group, `delegate-<N>` for a delegate step, `signoff-<N>` for a sign-off step, `check-<N>` for a check step, `orchestrate-<N>` for an orchestrate step (N is the step's 1-based position; a role name too long for a 48-character id is cut to fit) | unique within the flow | The step's id, used by `inputs[].from`, receipts and resume. |
| `flows.<name>.steps[].role` | name | none | a role name | The role that runs the step. Exactly one of `role`, `parallel`, `delegate`, `signoff`, `check` and `orchestrate` is required. |
| `flows.<name>.steps[].repeat_watch` | boolean | the flow's `repeat_watch`, else the recorded `flows.protections` value | `true`, `false`; role steps only (refused on a parallel group, a delegate, sign-off or check step) | *ACP only.* The repeated-failure watch for this step, over the flow's key and the switch. Written into the definition only when set. |
| `flows.<name>.steps[].requirements_gate` | boolean | `false` | `true` or `false`; a parallel group with a `review` or `findings` output that reads a `plan` and no `patch`, `review` or `findings` | Stop the flow with `flow.requirements_unmet` when a requirement of the plan is unmet in the group's combined requirements table. Records `not_run` instead, never a stop, when the plan numbers no requirement or no member wrote a ledger. Written into the definition only when set. See [Combined requirements](../workflows/defining-flows.md#combined-requirements). |
| `flows.<name>.steps[].parallel` | list of names | none | 1 to 16 distinct role names | Roles that run side by side on one snapshot, usually reviewers. A parallel group cannot be reviewed, retried, given `long_run` or set `no-edits`. |
| `flows.<name>.steps[].delegate` | mapping | none | `mode`, `lead`, `worker`, `citer`, `max_workers`, `max_rounds` | A lead role writes a task list; Garuda runs one worker session per task in parallel, then the lead starts another round or writes the summary. Its `outputs` default to `[notes, summary]` and may only drop `notes`; `inputs`, `prompt` and `limits` (applied to each session) are allowed; `write_policy`, `review`, `retries` and `long_run` are refused, and so is `from: STEP:MEMBER` naming it. Checked and dashboard-started flows refuse it (`flow.delegate_verification_unavailable`) unless `approvals.owned_delegate` is on and its `mode` is `research`. Its sessions run on the host under a guardrail, not in confinement: see below the table. |
| `flows.<name>.steps[].signoff` | mapping | none | `artifact`, `timeout_min`, `max_rounds` | Wait for a person to approve the artifact of the plain role step just before it ([Sign-off steps](../workflows/defining-flows.md#sign-off-steps)). Refused unless `approvals.signoff_steps` is true (`config.signoff_disabled`). It launches no agent and sets no other key; it is never the first step, and the step before it is not parallel, delegate, reviewed, long-running or a sign-off. A dashboard start refuses it (`flow.signoff_unsupported`). |
| `flows.<name>.steps[].signoff.artifact` | string | required | `plan`, `notes`, `summary` (declared in the previous step's `outputs`) | The artifact shown. The answer is bound to its sha256; a changed artifact is asked for again. |
| `flows.<name>.steps[].signoff.timeout_min` | integer | none (no limit) | 1 to 10080 | With no answer by then, the flow stops with `flow.signoff_expired` at the next resume; it never approves. |
| `flows.<name>.steps[].signoff.max_rounds` | integer | 1 | 0 to 10 | Rejection notes sent back to the previous step, which runs again with the note fenced. A rejection without a note or past this stops the flow with `flow.signoff_rejected`. |
| `flows.<name>.steps[].delegate.mode` | string | none (research) | `edit` | `edit` makes the step [parallel editing](../workflows/defining-flows.md#parallel-editing): each task gets `paths`, each worker edits its own copy of the workspace with its own role's permissions, and Garuda combines their changes into the workspace, all or nothing. Refused unless `approvals.parallel_edits` is true (`config.parallel_edits_disabled`). With it: `max_workers` 1 to 8 (default 3), `max_rounds` only 1 (worker rounds; review rounds are `review.max_rounds`), no `citer`, `review` allowed ([review rounds](../workflows/defining-flows.md#review-rounds-on-a-parallel-editing-step)), `retries`, `long_run`, `write_policy` and `on_result` refused, `outputs` `[notes, patch]` (the default) or `[patch]`, lead and worker external harness roles that are not read-only. Stored only when written, so other definitions keep their digest. The rows below describe a research step. |
| `flows.<name>.steps[].delegate.lead` | name | required | a role name | The role that plans, delegates and writes the summary. Every permission request it makes is denied. |
| `flows.<name>.steps[].delegate.worker` | name | required | a role name | The role each task runs as. Only ACP tool kind `fetch` is approved, when an allow-once option is offered, and only for a web search or a public `http`/`https` URL (no userinfo, no IP literal that is not globally routable in any form, not `localhost`, a single-label name or a name ending in `.local`, `.localhost`, `.internal`, `.lan` or `.home.arpa`); everything else is denied and recorded with its reason. The lead, the worker and the citer must run on `claude` with `permissions: smart` (`flow.delegate_role_unsupported`; Codex is refused because its read-only mode runs read-only commands in its own sandbox without asking). |
| `flows.<name>.steps[].delegate.citer` | name | none | a role name | Optional. After the lead's summary is accepted, one citer session, launched like a lead session (every request denied), adds citations from the workers' notes to it; its summary becomes the step's `summary` output, and the lead's uncited summary stays named in the receipt. An unusable reply gets one repair session, then `flow.output_missing`, or `flow.artifact_malformed` for a stray or unclosed block and `flow.artifact_too_large` for a summary over 64,000 characters. Not stored in the step when unset, so a definition without it keeps its digest. |
| `flows.<name>.steps[].delegate.max_workers` | integer | 4 | 1 to 16 | Tasks per round; more is an invalid task list, never cut. At most `harnesses.<id>.max_parallel` workers run at once; the rest wait. A session refused because the harness has no free capacity (held by runs outside this flow) gives its slot back and tries again every 5 seconds; a round (or a lead turn) has one wait budget of 10 minutes, or the step's `limits.deadline_min` when shorter, which starts at its first capacity refusal, and a worker still without capacity then fails with "no harness capacity became free". |
| `flows.<name>.steps[].delegate.max_rounds` | integer | 2 | 1 to 5, and `max_workers` x `max_rounds` at most 30 | Worker rounds; the lead takes up to `max_rounds + 1` turns. |
| `flows.<name>.steps[].orchestrate` | mapping | none | `lead`, `agents`, `max_rounds`, `max_parallel` | A lead role splits the task across named agents, calls them back and finishes with a summary (#1234). Refused at load unless [`flows.orchestrate`](#flowsorchestrate-in-settingsyaml) is on in your user-level `settings.yaml` (`config.orchestrate_disabled`). Its `outputs` are `[summary]` (the default); `inputs`, `prompt`, `limits` and [`review`](../workflows/defining-flows.md#review-or-check-an-orchestrate-step) are allowed; `write_policy`, `retries`, `long_run`, `on_result`, `max_hops` and `repeat_watch` are refused. A flow with a [check step](../workflows/defining-flows.md#review-or-check-an-orchestrate-step) may have the step on its main line: no failure route may target it and no route may lead back to it. A flow with `on_result` and no check step refuses it. Every role it names must exist; external harness roles, [native-loop roles](#native-loop-roles-in-an-orchestrate-step) and [read-only roles](#read-only-roles-in-an-orchestrate-step) can be mixed. It runs from `garuda flow run`, with or without `--check`, and from the dashboard; queued and quota-recovered runs refuse it, and so do checked and dashboard runs while `approvals.confined_copies` is on, or when the lead or an agent is read-only on an external harness (`flow.orchestrate_unsupported`). A check step is still refused in checked and dashboard runs (`flow.branching_unsupported`). The workspace must be a Git repository (`flow.delegate_workspace_unsupported`). The lead works in a throwaway copy; each task runs in its own copy with its agent's role (runtime, model, permissions, `approvals.allow`) and may change only its `paths`; accepted changes gather in an integration copy, and only the lead's final summary applies them to your workspace, refused if the workspace changed meanwhile. The summary is the step's `summary` output, printed by `garuda flow run`; if the lead's last turn gives no usable summary even after its retry, Garuda still applies the accepted work and writes the summary itself (the task table), with the warning `flow.orchestrate_lead_no_summary`. A task with `paths` that changes nothing and returns its notes is done. After a stop, [`garuda flow resume`](../workflows/recovery.md#resuming-an-orchestrate-step) keeps the finished rounds and tasks. |
| `flows.<name>.steps[].orchestrate.lead` | name | required | a role name | The role whose sessions plan the work, hand out tasks and write the summary. The same role may also back an agent; each is its own session. |
| `flows.<name>.steps[].orchestrate.agents` | mapping | required | 1 to 16 entries: `NAME: PROMPT` or `NAME: {role, prompt, web}` | The agents the lead may hand tasks to. With a plain prompt the name is the role; the mapping form names the `role` (default: the name), so two agents can share a role with different prompts. A prompt follows the rules of a step `prompt` (1 to 4,000 characters, no `[garuda]` line, no `fence=`). |
| `flows.<name>.steps[].orchestrate.agents.<name>.web` | boolean | `false` | `true`, `false` | Lets this agent fetch public web pages and search, as a research delegate worker may. Refused where it would have no effect: on a native-loop role (`harness: native`; give that role's agent definition the web tools instead) and on a read-only role. |
| `flows.<name>.steps[].orchestrate.max_rounds` | integer | 3 | 1 to 5 | Rounds of agent tasks; the lead takes up to `max_rounds + 1` turns, the last a final summary. Raising it before a [resume](../workflows/recovery.md#resuming-an-orchestrate-step) keeps the finished rounds, when the file is not part of the workspace. |
| `flows.<name>.steps[].orchestrate.max_parallel` | integer | 3 | 1 to 6, and `2 x (max_rounds + 1) + max_parallel x max_rounds` at most 30 | Tasks per round, run at once (also limited by `harnesses.<id>.max_parallel`). The bound counts every lead turn with its one retry and every task. |
| `flows.<name>.steps[].write_policy` | string | `edits` | `edits`, `no-edits` | The step is no-edits when either the step or its role says `no-edits`. Refused as `no-edits` on a parallel group. |
| `flows.<name>.steps[].inputs` | list | none | artifact types or `{type, from}` mappings | What the step receives. Each input must be an output of an earlier step; a type is asked for plainly or by producer, never both, and the same producer at most once. |
| `flows.<name>.steps[].inputs[]` | string or mapping | none | `plan`, `patch`, `review`, `findings`, `notes`, `summary`, or a mapping with `type` and `from` | A plain type takes the latest earlier artifact of that type (every member's, after a parallel group). |
| `flows.<name>.steps[].inputs[].type` | string | required in the mapping form | `plan`, `patch`, `review`, `findings`, `notes`, `summary` | The artifact type to take from the named producer. |
| `flows.<name>.steps[].inputs[].from` | string | required in the mapping form | an earlier step id, or `GROUP:ROLE` for one member of a parallel group | The producer; it must declare that type in `outputs`. `from: GROUP` takes every member's artifact. |
| `flows.<name>.steps[].outputs` | list of strings | none | `plan`, `patch`, `review`, `findings`, `notes`, `summary` | Artifacts the step must end its reply with; a missing or malformed block gets one repair turn on ACP steps. |
| `flows.<name>.steps[].prompt` | string | none | 1 to 4,000 characters after stripping; no line starting with `[garuda]`, no `fence=`, no control characters but newlines and tabs | This step's own instructions, sent after the task and the step's `[garuda]` role line as operator text (not fenced), on every attempt, review round, resume and long-step rotation, on ACP and native roles. Refused on a parallel group. The terminal reviewer may set one; its review packet is unchanged. Receipts record its size and digest as the `step_prompt` part of `measure.prompt.parts`. |
| `flows.<name>.steps[].retries` | integer | 0 | 0 to 10 | Extra attempts for a plain step that failed or gave no usable output. Refused on a parallel group, a reviewed step and the terminal reviewer of a reviewed flow; checked flows refuse a flow that sets it (`flow.retries_unsupported`) unless `approvals.owned_shapes` is on. |
| `flows.<name>.steps[].on_result` | mapping | none | `done`, `flow.step_failed`, `flow.output_missing`, `flow.artifact_malformed`, `flow.artifact_too_large`, `flow.step_cut_off` to a step id of this flow | The step to run next for that result of this step's attempt ([Branch on a step result](../workflows/defining-flows.md#branch-on-a-step-result)). Needs [`flows.branching`](#flowsbranching-in-settingsyaml) on, else the flow is refused before it starts (`flow.branching_disabled`). Refused at load: an unknown result or target, a route to the step itself or to the terminal reviewer, a loop without `max_hops`, a graph that cannot reach the end, on a reviewed step, the terminal reviewer, a parallel group or a delegate step, with `retries`, and in a flow with a parallel group or a delegate step, or with a sign-off step (`config.branching_signoff_unsupported`). Quota-recovered runs refuse it (`flow.branching_unsupported`); checked and dashboard runs refuse it too unless `approvals.owned_shapes` is on. Stored only when written, so other flows keep their digest. |
| `flows.<name>.steps[].check` | string or mapping | none | `run`, `cwd`, `env` as in a [`checks:`](#checks) entry, plus `timeout_min` (1 to 120, default 15) | A check step: Garuda runs the command in the flow's workspace and launches no agent; its result is `check.passed` (exit 0) or `check.failed` ([Check steps](../workflows/defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail)). Needs [`flows.check_steps`](#flowsbranching-in-settingsyaml) and `flows.branching` on (`flow.check_steps_disabled`, `flow.branching_disabled`). The step may also set only `id`, `outputs: [findings]`, `on_result` (`check.passed`, `check.failed`) and `max_hops`. Refused at load: `mode: docker`, another step key, and a check step in a reviewed flow. In a project file, the flow needs trust and is withheld until trusted. Stored only as written. |
| `flows.<name>.steps[].check.run` | string or list of strings | required | a shell command string, or a non-empty argv list | The command of a check step, as [`checks[].run`](#checks). A bare string for `check` is the same as `{run: STRING}`. |
| `flows.<name>.steps[].check.cwd` | string | `.` | a relative path inside the repository, without `..` | Where the check step's command runs. |
| `flows.<name>.steps[].check.env` | mapping | none | variable names to non-empty strings | Added to the environment of the check step's command. |
| `flows.<name>.steps[].check.timeout_min` | integer | 15 | 1 to 120 | How long the check step's command may run, in whole minutes. |
| `flows.<name>.steps[].max_hops` | integer | none | 1 to 10 | How many times this step's `on_result` routes may be taken in one flow; one more stops the flow with `flow.max_hops_reached` (resumable, except in a checked or dashboard flow, where it is final). Every loop must pass through a step that sets it. Refused without `on_result`. |
| `flows.<name>.steps[].review` | mapping | none | `by`, `max_rounds`, `independent`, `gate`, `verify_reported_model` | Has the flow's last step review this step and send it back with findings. |
| `flows.<name>.steps[].review.by` | name | required when `review` is set | the role of the flow's last step | The terminal reviewer. It must not be the step's own role (on a delegate step with `mode: edit`, its lead or worker role; on an `orchestrate` step, the role of its lead or of any agent), and the last step must output `review`. |
| `flows.<name>.steps[].review.max_rounds` | integer | 1 | 0 to 10 | Extra review rounds: at most `max_rounds + 1` coder and reviewer rounds. On a delegate step with `mode: edit`, each round runs the whole step again (lead, workers, combine); on an `orchestrate` step too, on top of the work already applied. |
| `flows.<name>.steps[].review.independent` | boolean | `true` | `true`, `false` | When true, the reviewer may not run as the same harness and model as the reviewed role (on a delegate step with `mode: edit`, the lead or the worker; on an `orchestrate` step, the lead or any agent), its fallbacks or a role it may consult (`flow.review_not_independent`); `false` records the check as waived. |
| `flows.<name>.steps[].review.gate` | string | `strict` | `strict`, `labels` | `strict` derives severity from explicit signals: an `unmet` requirement in the review's ledger, or a minor or nit finding that cites one or itself states that a check fails or a stated requirement is not met, requests changes, and the finding sent back says what blocked it. An `unverified` requirement does not block; a structured finding's `verification` is not read. `labels` trusts the reviewer's labels (only blocker or major). |
| `flows.<name>.steps[].review.verify_reported_model` | boolean | `false` | `true`, `false` | When true, a review whose reviewer's harness reported the same model as an attempt of the reviewed step on the same runtime is not independent (`flow.review_not_independent`). An unknown report never blocks. When false, the reported models, matches and `model_mismatch` facts are still recorded and shown by `flow show`, but do not change the decision. See [reported models](../workflows/defining-flows.md#reported-models). |
| `flows.<name>.steps[].limits` | mapping | the flow's `limits` | at least one of `deadline_min`, `silence_min`, `tool_silence_min` | This step's liveness limits, overriding the flow's key by key. |
| `flows.<name>.steps[].limits.deadline_min` | integer | the flow's value, else none | 1 to 10080 | As `flows.<name>.limits.deadline_min`, for this step. A checked step that may run longer than one hour must set it. |
| `flows.<name>.steps[].limits.silence_min` | integer | the flow's value, else none | 1 to 1440 | *ACP only.* As `flows.<name>.limits.silence_min`, for this step. |
| `flows.<name>.steps[].limits.tool_silence_min` | integer | the flow's value, else 120 (or `silence_min` if longer) when `silence_min` is set | 1 to 1440, not shorter than the effective `silence_min` | *ACP only.* As `flows.<name>.limits.tool_silence_min`, for this step. |
| `flows.<name>.steps[].long_run` | mapping | the flow's `long_run` | the five `long_run` keys; `{}` takes every default | *ACP only.* Runs this step over many turns. Refused at load on a parallel group and at step start on a native role (`flow.long_run_unsupported`). |
| `flows.<name>.steps[].long_run.max_hours` | integer | the flow's value, else 12 | 1 to 24 | As `flows.<name>.long_run.max_hours`, for this step. |
| `flows.<name>.steps[].long_run.session_turns` | integer | the flow's value, else 20 | 1 to 200 | As `flows.<name>.long_run.session_turns`, for this step. |
| `flows.<name>.steps[].long_run.session_hours` | integer | the flow's value, else 4 or `max_hours` if shorter | 1 to 24, not longer than the effective `max_hours` | As `flows.<name>.long_run.session_hours`, for this step. |
| `flows.<name>.steps[].long_run.max_turns` | integer | the flow's value, else 200 | 1 to 1000 | As `flows.<name>.long_run.max_turns`, for this step. |
| `flows.<name>.steps[].long_run.no_progress_turns` | integer | the flow's value, else 3 | 1 to 50 | As `flows.<name>.long_run.no_progress_turns`, for this step. |

```yaml
version: 1
roles:
  planner: {harness: claude, model_id: sonnet, write_policy: no-edits}
  coder: {harness: codex, model_id: gpt-6.2-sol, permissions: auto}
  security: {harness: claude, model_id: sonnet, write_policy: no-edits}
  style: {harness: claude, model_id: haiku, write_policy: no-edits}
  reviewer: {harness: claude, model_id: haiku, write_policy: no-edits}
flows:
  build-review:
    description: Plan, build, then an independent review.
    isolation: worktree
    limits: {deadline_min: 720, silence_min: 30}
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch, summary]
        limits: {tool_silence_min: 180}
        long_run: {max_hours: 10, session_turns: 15, session_hours: 3,
                   max_turns: 200, no_progress_turns: 3}
        review: {by: reviewer, max_rounds: 2, independent: true}
      - id: final
        role: reviewer
        write_policy: no-edits
        inputs: [plan, patch]
        outputs: [review]
  fix-and-scan:
    steps:
      - {id: fix, role: coder, outputs: [patch], retries: 2}
      - {id: scan, parallel: [security, style], inputs: [patch], outputs: [findings]}
      - id: report
        role: planner
        inputs:
          - {type: patch, from: fix}
          - {type: findings, from: "scan:security"}
        outputs: [summary]
```

See [What passes between steps](../workflows/defining-flows.md#artifacts-inputs-and-outputs),
[Retries](../workflows/defining-flows.md#retries),
[Step limits](../workflows/long-running-steps.md#step-limits),
[Long steps](../workflows/long-running-steps.md#long-steps-the-turn-loop),
[Reviews](../workflows/defining-flows.md#review-loops) and
[Worktree flows and checkpoints](../workflows/long-running-steps.md#worktree-isolation-and-checkpoints).

A delegate step's sessions are a guardrail, not confinement. Each runs on the
host in its own empty scratch directory under the flow's session directory, in
Claude's ask-before-change mode (`default`) whatever its role names, without its
role's `approvals.allow`. Garuda checks that your workspace and every scratch
directory are unchanged afterwards (`flow.no_edits_changed` withholds the
outputs; a worker that wrote to its scratch directory counts as failed), and
refuses to start when it cannot take that baseline (`flow.workspace_uncheckable`).
A worker's notes are at most 8,000 characters. What remains possible:

- Garuda sees only the requests the harness asks about. Tools the harness runs
  without asking (such as reading files under its empty working directory) are
  not seen by Garuda.
- Allow rules in your own harness settings (for example Claude Code's
  `settings.json`) apply to these sessions and can approve what Garuda would deny.
- A harness process could still write elsewhere on the host; the workspace check
  covers only the workspace.
- A web page can steer a worker into fetching public URLs of the page's choosing,
  and those requests can carry whatever the worker knows: its task and its notes.
- Host names are not resolved, so a public name that resolves to a private
  address is not detected.
- Every URL a fetch request names is checked wherever it appears (its title,
  any field), so a web search whose query contains a private or local URL is
  denied like a fetch of it. The `url` (or `uri`) field is checked strictly; the
  scan of free text for URLs is best effort, and a schemeless `localhost:3000/x`
  written in a query is not recognized as a URL.
- A host must be written in plain ASCII: an internationalized name is fetched by
  its `xn--` form, and any other non-ASCII host is denied.
- The harness follows redirects itself: Garuda checks only the URLs a request
  names, so a public page that redirects to a private address is not detected.

## checks

Commands that verify a session or a checked flow. Checks accumulate across
your file, the project file and `--check` flags, and an identical check (same
`run`, `cwd`, `env`, `mode` and `image`) is listed once. A project's checks are
withheld until you trust the file.

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `checks` | list | none | strings or mappings | The configured checks. |
| `checks[]` | string or mapping | none | a command string, or a mapping with `run`, `cwd`, `env`, `mode`, `image` | A bare string is the same as `{run: STRING}`. |
| `checks[].run` | string or list of strings | required | a shell command string, or a non-empty argv list | A string runs through the shell; a list runs as an argv without a shell. |
| `checks[].cwd` | string | `.` | a relative path inside the repository, without `..` | Where the command runs. |
| `checks[].env` | mapping | none | variable names to non-empty strings | Added to Garuda's environment for the command. Quote numbers (`"8080"`), since a YAML number is refused. |
| `checks[].mode` | string | `host` | `host`, `docker` | Where the check runs. `docker` runs the command in a container: your workspace mounted read-only at `/workspace` (`cwd` inside it), no network, your own user and group (never root) without capabilities, writable `/tmp` and `/scratch` (also `HOME` and `TMPDIR`), and only the check's `env` (no host environment). The same timeout, output capture and fingerprint rule apply, and a write into the workspace fails as a read-only filesystem. With no Docker, or the image not present locally, `garuda run`, `garuda flow run` and `garuda flow resume` refuse before any agent or step starts (`verification.docker_unavailable`, `verification.docker_image_missing`); if Docker goes away during a run the check is `refused` with the same code and never counts as passed. The container is labelled `garuda.check=<session id>` (a flow's checks: the flow session) and with the Garuda process that launched it; if that process is killed mid-check, `garuda runtime recover --session <id>` removes the container once the process is proved gone. |
| `checks[].image` | string | `python:3.12-slim` | a local Docker image reference | *`mode: docker` only* (refused on a host check). The image the check runs in. Garuda never pulls it: `docker pull` or `docker build` it first. |

```yaml
version: 1
checks:
  - python -m pytest -q
  - run: [npm, test]
    cwd: web
    env: {CI: "1", PORT: "8080"}
    mode: host
  - run: python -m pytest -q -p no:cacheprovider
    mode: docker
    image: my-checks:latest
```

See [Check entries](../workflows/checked-flows.md#check-entries).

## check_limits

Time limits for checks, in whole seconds. Your file may set any value up to
the maximum; a project file may only lower the value it would otherwise get
(`config.project_widening` names the key it tried to raise). The limits are
frozen into a checked flow's check request, so `flow resume` keeps them.

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `check_limits` | mapping | none | `timeout_sec`, `phase_timeout_sec` | Check time limits. |
| `check_limits.timeout_sec` | integer | 900 | 1 to 14400 (4 hours) | One check command, including each `--check CMD` of a plain run; a command that runs out fails as timed out. |
| `check_limits.phase_timeout_sec` | integer | 3600 | 1 to 43200 (12 hours) | Every check of a checked flow together; running out stops verification with `verification.phase_timeout`. |

```yaml
version: 1
check_limits:
  timeout_sec: 7200
  phase_timeout_sec: 21600
```

See [Check time limits](../workflows/checked-flows.md#check-time-limits).

## consults

Limits for consults (one role asking another a question mid-task). At every
layer the smaller value wins: a project value can only lower yours (or the
default below when you set none), and a higher one is ignored rather than
refused. The whole section is *Native harness
only* in practice, since only native askers are offered the `consult` tool
today.

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `consults` | mapping | none | the keys below | Consult limits. |
| `consults.max_per_session` | integer | 5 | 0 to 100 | Consults one session may make; `0` turns them off. Never more than 100 per root task. |
| `consults.timeout_sec` | integer | 600 | 1 to 3600 | One consult's wall-clock deadline, from admission to cleanup. |
| `consults.max_question_chars` | integer | 4000 | 1 to 100000 | Longest question accepted. |
| `consults.max_brief_tokens` | integer | 2048 | 1 to 32768 | Longest brief sent with the question, counted as 4 characters per token. |
| `consults.max_answer_chars` | integer | 8000 | 1 to 100000 | Longest answer returned; a longer one is cut to this length. |
| `consults.max_turns` | integer | 4 | 1 to 50 | *Native harness only.* Turns a native consulted role may take. |
| `consults.max_output_tokens` | integer | 2048 | 1 to 32768 | *Native harness only.* Output tokens per model call of a native consulted role. |

```yaml
version: 1
consults:
  max_per_session: 3
  timeout_sec: 300
  max_question_chars: 2000
  max_brief_tokens: 1024
  max_answer_chars: 4000
  max_turns: 4
  max_output_tokens: 2048
```

See [Consults](../workflows/roles.md#consults).

## sessions

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `sessions` | mapping | none | `isolation`, `keep_days` | Session settings. |
| `sessions.isolation` | string | none (`shared`) | `shared`, `worktree`, `auto` | The default for `--isolation` on `garuda run` (a queued `--bg` run keeps the value it was queued with). An explicit `--isolation` wins. A project may set it. `--resume` takes no default: a resumed session keeps the workspace it ran in. A run that refuses `--isolation worktree` refuses the configured value the same way and names `sessions.isolation` in the message: `--no-edits` or a `write_policy: no-edits` role (`config.conflict`), `--fork` (`context fork cannot combine ...`), a non-local `--workspace-kind` (`worktree.unsupported_kind`), or a workspace that can't hold a worktree (for example `worktree.no_commit`). Pass `--isolation shared` for that run. Flows use `flows.<name>.isolation` instead, and starter and dashboard starts don't read it. |
| `sessions.keep_days` | integer | unset (nothing is pruned) | 1 to 3650 | When a worktree flow starts, Garuda deletes the checkpoint refs of earlier worktree flows whose newest checkpoint is older than this; a flow still running keeps its refs. User-only: any project value is `config.project_widening`. |

```yaml
version: 1
sessions:
  isolation: worktree   # garuda run edits its own worktree unless you pass --isolation
  keep_days: 30
```

## approvals

| Key | Type | Default | Allowed values | Notes |
|---|---|---|---|---|
| `approvals` | mapping | none | `park_timeout_sec`, `signoff_steps`, `parallel_edits`, `owned_delegate`, `confined_copies`, `owned_shapes` | Approval settings for runs answered outside the terminal. |
| `approvals.park_timeout_sec` | integer | 300 | 30 to 86400 (24 hours) | How long an approval parked by a run queued from the dashboard (**Queue in background**) or by an ACP server session waits in the inbox before it is denied. A project may only lower it: a project value at or above yours (or the default) is ignored. A foreground dashboard step uses the dashboard's own 5-minute timeout instead. |
| `approvals.signoff_steps` | boolean | `false` | `true`, `false` | Allow flows with [sign-off steps](../workflows/defining-flows.md#sign-off-steps). While it is off, a flow with a `signoff` step is refused at load (`config.signoff_disabled`). A project file may turn it off, never on (`config.project_widening`). |
| `approvals.parallel_edits` | boolean | `false` | `true`, `false` | Allow [parallel editing](../workflows/defining-flows.md#parallel-editing), a delegate step with `mode: edit`. While it is off, such a flow is refused at load (`config.parallel_edits_disabled`) and at run (`flow.parallel_edits_disabled`). A project file may turn it off, never on (`config.project_widening`). |
| `approvals.owned_delegate` | boolean | `false` | `true`, `false` | Let a [checked flow](../workflows/checked-flows.md#delegate-steps-in-a-checked-flow) (`garuda flow run` with `--check`, Linux only) run a delegate step (`mode: research`, or `mode: edit` with `approvals.parallel_edits`), and a [dashboard start](../guides/web-dashboard.md#flows) run one too, with or without checks, each session in its own supervised worker. While it is off, such a flow is refused before anything starts (`flow.delegate_verification_unavailable`). A project file may turn it off, never on (`config.project_widening`). |
| `approvals.owned_shapes` | boolean | `false` | `true`, `false` | Let a [checked flow](../workflows/checked-flows.md#retries-parallel-groups-and-branching) (`garuda flow run` with `--check`, Linux only) and a checked [dashboard start](../guides/web-dashboard.md#flows) run step `retries`: each attempt runs in its own supervised worker with its own closure proof and evidence, and the checks run once on the final workspace. It also lets a checked flow and a dashboard start (with or without checks) run a [parallel group](../workflows/checked-flows.md#parallel-groups): each member in its own supervised read-only worker in the workspace, every closure proved before the group's evidence. And it lets them run a flow whose steps use [`on_result`](../workflows/checked-flows.md#branching) (with `flows.branching` on): every visit in its own supervised worker, the same hop limits, the checks once on the final workspace; a flow with a check step stays refused (`flow.branching_unsupported`). A resume keeps the value the flow started with. While it is off, such a flow is refused: retries before anything starts (`flow.retries_unsupported`), a parallel group when the flow reaches it (`flow.parallel_verification_unavailable`) or at the dashboard preview (`starter.parallel_ownership_unavailable`), `on_result` before anything starts or at the preview (`flow.branching_unsupported`). A project file may turn it off, never on (`config.project_widening`). |
| `approvals.confined_copies` | boolean | `false` | `true`, `false` | Lock each session of a delegate step with `mode: edit` that runs owned (`approvals.owned_delegate`: a checked flow or a dashboard start) to [its own copy](../workflows/checked-flows.md#lock-each-copy-to-its-session): its harness runs in its own user, mount and PID namespaces with a Landlock rule set on top, and can write only its copy, its own temporary directory, its own private harness state (the session, cache and database entries of `~/.claude` and `~/.codex`, and `~/.cache/claude-cli-nodejs`, are covered by private ones; the login, settings, hooks and plugins stay the real ones, read-only; Claude Code refreshes a login near expiry outside the lock before each session) and `/dev/null`; other copies, Garuda's records and local service sockets are hidden. Linux only (5.13 or later, Landlock, unprivileged user namespaces, x86_64 or aarch64); anywhere else, or when a harness's state directory and Garuda's sessions or the workspace overlap, the flow is refused before anything starts (`flow.copy_confinement_unavailable`). A dashboard start binds it into its authority. A project file may turn it off (`confined_copies: false`), never on (`config.project_widening`). A flow run from a terminal without `--check` is unchanged. |

```yaml
version: 1
approvals:
  park_timeout_sec: 1800
```

See [Approvals in flows](../workflows/run-watch-resume.md#approvals).
A role's command allow-list is `roles.<name>.approvals.allow`, in
[roles](#roles).

## Keys that belong in settings.yaml

These top-level keys are `settings.yaml` keys. In a `garuda.yaml` (user or
project) each one is refused with `config.conflict` and a pointer to
`garuda config migrate`; nothing is migrated automatically.

| Key | What happens |
|---|---|
| `runtimes` | Refused. `garuda config migrate` turns each trusted `runtimes[].runtime_id` into an empty `harnesses.<id>` entry. |
| `capacity` | Refused. `garuda config migrate` copies `capacity.<id>` to `harnesses.<id>.max_parallel` (a value that disagrees with an existing one is `config.conflict`). |
| `disabled_runtimes` | Refused; stays in `settings.yaml`. |
| `runtime_refs` | Refused; stays in `settings.yaml`. |
| `routing` | Refused; stays in `settings.yaml`. |
| `models` | Refused; stays in `settings.yaml`. |
| `model_bindings` | Refused; stays in `settings.yaml`. |
| `model_bindings_default` | Refused; stays in `settings.yaml`. |
| `model_binding` | Refused; stays in `settings.yaml`. |
| `collection` | Refused; stays in `settings.yaml`. |
| `agents` | Refused; stays in `settings.yaml` (for example `agents.project_ceiling`). A role's agent is `roles.<name>.agent`. |
| `hooks` | Refused; stays in `settings.yaml`. |
| `load_project_tools` | Refused; stays in `settings.yaml`. |
| `trust_project_hooks` | Refused; stays in `settings.yaml`. |
| `mcp_merge` | Refused; stays in `settings.yaml`. |
| `browser` | Refused; stays in the global `settings.yaml` (see [browser](#browser-in-settingsyaml)). |
| `notify` | Refused; stays in the global `settings.yaml` (see [notify](#notify-in-settingsyaml)). |
| `triggers` | Refused; stays in the global `settings.yaml` (see [triggers](#triggers-in-settingsyaml)). |
| `publish` | Refused; stays in the global `settings.yaml` (see [publish and follow](#publish-and-follow-in-settingsyaml)). |
| `follow` | Refused; stays in the global `settings.yaml` (see [publish and follow](#publish-and-follow-in-settingsyaml)). |

`garuda config migrate` previews the user `garuda.yaml` built from your
`settings.yaml`; `--write` writes it and keeps a backup of an existing file. It
never removes anything from `settings.yaml`, and running it twice changes
nothing.

## settings.yaml keys at a glance

Every top-level key the global `settings.yaml` reads, and the page that
explains it. `garuda doctor` validates the file and reports a bad value as
`settings.invalid` with the key.

| Key | What it sets | Explained in |
|---|---|---|
| `models` | Named model aliases, including local models with an `api_base` | [Use a local model](../harness/models.md#use-a-local-model) |
| `model_bindings`, `model_bindings_default` | Named bindings, each with a `reasoning` alias and an optional `collection` alias, and the binding used when nothing else picks one (default `default`) | [Name your models in settings](../harness/models.md#name-your-models-in-settings) |
| `model_binding` | In a project's `.agent/settings.yaml`: picks one of your bindings. A project cannot define models, bindings or an `api_base` | [How the model is chosen](../harness/models.md#how-the-model-is-chosen) |
| `collection` | The cheaper collection model for read-only investigation jobs | [A cheaper model for investigation](../harness/subagents.md#a-cheaper-model-for-investigation) |
| `routing` | Rules that choose the starting runtime when you name none | [Choose the starting runtime](../features/routing-and-handoff.md#choose-the-starting-runtime) |
| `runtimes` | Manifests for your own ACP harnesses | [Custom ACP servers](../guides/external-harnesses.md#custom-acp-servers) |
| `disabled_runtimes`, `runtime_refs` | Harness ids turned off, and project aliases for runtime ids | [External harnesses](../guides/external-harnesses.md) |
| `capacity` | A map of runtime id to a positive integer: how many runs of that runtime may be active at once | [Runtime capacity](../features/usage-and-limits.md#runtime-capacity) |
| `agents.project_ceiling` | The loosest permission a project agent or project role may have: `readonly`, `smart` (default), `auto` or `yolo` | [Project agents and the ceiling](../harness/permissions.md#project-agents-and-the-ceiling) |
| `hooks`, `reminders` | Shell hooks around tool calls and sessions, and conditional reminders | [Hooks](../harness/hooks.md) |
| `trust_project_hooks` | `true` or `false` (default `false`): run hooks and reminders a project's own `settings.yaml` declares. Global file only | [Project hooks](../harness/hooks.md#project-hooks) |
| `load_project_tools` | `true` or `false` (default `false`): import `.agent/tools/*.py`, which runs repository code. Global file only; `--load-project-tools` overrides it for one run | [Opting in](../harness/python-tools.md#opting-in) |
| `language_servers` | Language servers for the `lsp` tool and post-edit diagnostics | [Language servers](../harness/language-servers.md#configuration) |
| `mcp_merge` | `true` (default) merges the project MCP config with your global one; `false` uses the first file found. Read from the project's `settings.yaml`; the `GARUDA_MCP_MERGE` environment variable wins | [MCP servers](../harness/mcp.md) |
| `observability.trace_detail` | `metadata` (default) or `commands`: how much of an external harness's run the saved trail keeps. Your settings only; an unknown value keeps `metadata` | [Study traces](../features/usage-and-limits.md#study-traces) |
| `browser` | Turns on the `browser` tool | [browser](#browser-in-settingsyaml) |
| `notify` | Tells you when a flow stops or waits | [notify](#notify-in-settingsyaml) |
| `triggers` | Flows that start by themselves: on a schedule, from GitHub or from a webhook | [triggers](#triggers-in-settingsyaml) |
| `publish`, `follow` | `garuda flow publish` and `garuda flow follow` | [publish and follow](#publish-and-follow-in-settingsyaml) |
| `flows.branching`, `flows.check_steps` | Result routing and check steps in flows | [flows.branching](#flowsbranching-in-settingsyaml) |
| `flows.keep_awake` | Keep the machine awake while a flow runs | [flows.keep_awake](#flowskeep_awake-in-settingsyaml) |
| `flows.protections` | One switch for several flow protections | [flows.protections](#flowsprotections-in-settingsyaml) |
| `flows.orchestrate` | Orchestrate steps in flows | [flows.orchestrate](#flowsorchestrate-in-settingsyaml) |
| `harnesses.managed_versions` | Side-by-side harness versions | [harnesses.managed_versions](#harnessesmanaged_versions-in-settingsyaml) |
| `runtime.tree_cleanup` | Stop a step's leftover processes | [runtime.tree_cleanup](#runtimetree_cleanup-in-settingsyaml) |

A small global file that allows two Claude Code runs at once, turns on two flow
switches and keeps each tool call's command in saved trails:

```yaml title="~/.agent/settings.yaml"
capacity:
  claude: 2
flows:
  protections: true
  keep_awake: true
observability:
  trace_detail: commands
```

## Environment variables

| Variable | Purpose |
|---|---|
| `GARUDA_GLOBAL_SETTINGS` | Read the global settings from this path instead of `~/.agent/settings.yaml`. Your user `garuda.yaml` is read from the same folder |
| `GARUDA_SESSIONS_DIR` | Keep the session store here instead of `~/.agent/sessions` |
| `GARUDA_LEASES_DIR` | Keep the workspace leases here instead of `~/.agent/leases`. Sessions that may share a workspace must use the same folder |
| `GARUDA_REASONING_MODEL`, `GARUDA_MODEL` | The native reasoning model; `GARUDA_REASONING_MODEL` beats the older `GARUDA_MODEL`, and `--model` beats both |
| `GARUDA_COLLECTION_MODEL` | The native collection model, used only when collection is enabled |
| `GARUDA_MODEL_MAX_CONCURRENCY` | Cap on concurrent model calls per provider |
| `GARUDA_TOKEN_PRICES` | Price overrides for cost figures in reports ([details](../harness/models.md#environment-variables)) |
| `GARUDA_MCP_MERGE` | `1`, `true`, `yes` or `on` merges project and global MCP configs; `0`, `false`, `no` or `off` uses the first file found. Beats `mcp_merge` |
| `GARUDA_MCP_MAX_DIRECT_TOOLS` | Above this many MCP tools (default 10) an agent searches for a tool instead of getting every schema in its prompt ([details](../harness/mcp.md#many-tools)) |
| `SERPAPI_API_KEY` | `web_search` uses SerpAPI when this is set, otherwise DuckDuckGo |
| `DOCKER_HOST` | The Docker host of a `remote` workspace when `--docker-host` is not passed |
| `GARUDA_SERVE_TOKEN` | Bearer token for `garuda serve` when `--token` is not passed |
| `GARUDA_WEB_TOKEN` | Token for `garuda web`; without it each start makes a new random one |
| `GARUDA_RECOVERY_ROOT` | The private store of [`garuda recovery`](cli.md#quota-recovery); export it before enabling recovery and before starting flows |
| `GARUDA_TRIGGERS_ROOT` | The private folder of [`garuda triggers`](cli.md#triggers); set it before `garuda triggers enable` |
| `GARUDA_NOTIFY_EVENT`, `GARUDA_NOTIFY_FLOW` | Set by Garuda in the environment of a [`notify.command`](#notify-in-settingsyaml); not read by Garuda |
| `GARUDA_TRACING`, `OTEL_EXPORTER_OTLP_ENDPOINT` | OpenTelemetry export for a Python program that calls `garuda.observability.configure_tracing()`: `1` turns it on, `console` prints the spans, and the second names the collector. The `garuda` command does not call it |

## browser (in settings.yaml)

The built-in `browser` tool lets a native agent use a web browser through a
local browser bridge (today: Kimi WebBridge). The bridge drives **your real,
signed-in browser**, so read
[the browser tool page](../harness/browser.md)
before you turn it on. It is off by default and only the global settings file
(`~/.agent/settings.yaml`, or `GARUDA_GLOBAL_SETTINGS`) can turn it on:

```yaml
# ~/.agent/settings.yaml
browser:
  bridge: kimi-webbridge
  url: http://127.0.0.1:10086
```

| Key | Meaning |
|---|---|
| `browser.bridge` | Required. The bridge protocol; `kimi-webbridge` is the only one. |
| `browser.url` | The bridge address (default `http://127.0.0.1:10086`). Plain `http://` on a loopback host (`127.0.0.1`, `::1`, `localhost`) only, with no path; anything else refuses with `browser.non_loopback_url` or `browser.invalid`. |
| `browser.timeout` | Seconds one bridge call may take (default 30, at most 300). |
| `browser.max_output_bytes` | Largest tool result returned to the model (default 16000, at most 200000). Longer output is cut with a note. |

- An agent gets the tool only when the setting is present **and** its `tools`
  list names `browser`, for example
  `tools: {preset: none, add: [browser, read_file, write_file, task_complete]}`.
  An agent with no `tools` list does not get it.
- A `browser` key in a project's `settings.yaml` is ignored with the warning
  `agent.untrusted_project_browser`: a repository can't turn the tool on or
  point it at another address.
- An invalid entry fails the run of an agent that asks for the tool, and
  `garuda doctor` reports it. Agents that don't ask are unaffected.

## notify (in settings.yaml)

Tell a person when a flow finishes, stops, is quarantined, pauses on a usage
limit or parks an approval. Off unless the global settings file
(`~/.agent/settings.yaml`, or `GARUDA_GLOBAL_SETTINGS`) has a `notify` entry;
with none, flows behave exactly as before. How to use it:
[Get told when a flow stops or waits](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits).

```yaml
# ~/.agent/settings.yaml
notify:
  command: [notify-send, Garuda]          # optional
  webhook: https://ntfy.sh/my-garuda-topic # optional
  timeout_sec: 10
```

| Key | Meaning |
|---|---|
| `notify.command` | A program and its arguments as a list (argv; never run through a shell). It gets the event's JSON payload on stdin and `GARUDA_NOTIFY_EVENT` and `GARUDA_NOTIFY_FLOW` in its environment. A non-zero exit is a failed delivery. |
| `notify.webhook` | An `http://` or `https://` URL that gets the payload as a JSON `POST`. ntfy works as a plain webhook. Redirects are not followed. Treated as a secret: never printed, logged, exported or written to a flow's records. |
| `notify.timeout_sec` | Seconds each sink may take (default 10, 1 to 60). A slower sink is stopped and recorded as failed. |

- At least one of `command` and `webhook` is required; unknown keys are refused.
- Only the global file counts. A `notify` key in a project's `settings.yaml`
  is ignored, and in a `garuda.yaml` it is refused with `config.conflict`.
- An invalid entry is reported by `garuda doctor` as `settings.invalid`; a flow
  treats it as off (with a warning) and is never stopped by it.

## triggers (in settings.yaml)

Start a flow by itself when something happens. Only the global settings file
(`~/.agent/settings.yaml`, or `GARUDA_GLOBAL_SETTINGS`) counts, and nothing runs
until `garuda triggers enable`. How to use it: [Triggers](../features/triggers.md).

```yaml
# ~/.agent/settings.yaml
triggers:
  nightly-audit:
    on: {schedule: {at: "09:00", days: [mon, tue, wed, thu, fri]}}
    flow: dual-review
    task: "Review yesterday's commits for bugs. Do not change files."
    workspace: ~/code/my-app
    isolation: worktree
```

| Key | Meaning |
|---|---|
| `triggers.<name>` | Lower-case letters, digits, `-` and `_`, at most 64. |
| `on.schedule.at` | A 24-hour local time in quotes. `at` or `every` is required, not both. |
| `on.schedule.days` | With `at`: a list from `mon`, `tue`, `wed`, `thu`, `fri`, `sat`, `sun` (default: all). |
| `on.schedule.every` | `5m` to `7d`, in `m`, `h` or `d`. |
| `on.schedule.missed` | `skip` (default) or `run_once`: one run for all that were missed. |
| `on.github.repo` | `owner/name` on github.com. |
| `on.github.event` | `pull_request.opened`, `pull_request.updated`, `pull_request.labeled`, `issue.opened` or `issue.labeled`. |
| `on.github.label` | The label's name. Required for the `labeled` events and used only there. |
| `on.github.authors` | Required: 1 to 100 GitHub logins whose pull requests or issues may start the flow. |
| `on.github.forks` | `false` (default) or `true`: also take pull requests from forks, in a flow that runs only in Docker. |
| `on.webhook.when` | Optional: 1 to 20 top-level fields of the JSON body with the exact value each must have (text, number, `true`, `false` or `null`). `on: {webhook: {}}` takes every request. A secret is refused here. |
| `flow`, `task`, `workspace` | Required. `workspace` is a full path or starts with `~/`. |
| `isolation` | `shared` or `worktree` (default: the flow's own). |
| `overlap` | `skip` (default) or `queue_one`. |
| `daily_limit` | Most runs in any 24 hours, 1 to 1000 (default 24). |

- Unknown or repeated keys and any invalid value refuse the whole block;
  `garuda doctor` reports it as `settings.invalid`.
- A `triggers` key in a project's `settings.yaml` is refused with
  `triggers.project_file`, and in a `garuda.yaml` with `config.conflict`.

## publish and follow (in settings.yaml)

Lets `garuda flow publish` push an approved worktree flow and open a pull
request with `gh`, and `garuda flow follow` send failing CI checks and review
comments back to a reviewed round. Off by default; only the global settings
file (`~/.agent/settings.yaml`, or `GARUDA_GLOBAL_SETTINGS`) can turn it on.
With it off, both commands refuse with `publish.disabled` and flows behave
exactly as before. How to use it:
[Publish a flow and follow its pull request](../workflows/publish-and-follow.md).

```yaml
# ~/.agent/settings.yaml
publish:
  enabled: true
  remote: origin
  allowed_commenters: [octocat]
follow:
  max_rounds: 3
  poll_sec: 60
```

| Key | Meaning |
|---|---|
| `publish.enabled` | `true` turns both commands on (default `false`). Must be a boolean. |
| `publish.remote` | The Git remote the branch `garuda/<flow id>` is pushed to (default `origin`). |
| `publish.allowed_commenters` | GitHub logins whose comments (issue comments, review comments, review bodies) start a round; compared case-insensitively. Default: only the user `gh` is logged in as. Anyone else's comment starts nothing. |
| `follow.max_rounds` | Rounds per pull request (default 3, 1 to 10). At the cap the follow stops with `follow.max_rounds`. |
| `follow.poll_sec` | Seconds between polls (default 60, 10 to 3600). |

- Unknown keys are refused, and an invalid entry refuses both commands with
  `publish.invalid_setting`; it is never read as on.
- Only the global file counts. A `publish` or `follow` key in a project's
  `settings.yaml` is not read, and in a `garuda.yaml` it is refused with
  `config.conflict`.

## flows.branching (in settings.yaml)

Lets a flow step route on its result. It is off by default and is read only
from the global settings file (`~/.agent/settings.yaml`, or
`GARUDA_GLOBAL_SETTINGS`); with no entry, flows behave exactly as before. This
is not the `flows:` map of flow definitions in `garuda.yaml`; a `flows` key in
a project's `settings.yaml` is not read.

```yaml
# ~/.agent/settings.yaml
flows:
  branching: true
  check_steps: true   # also lets a flow have check steps (#1138)
```

| Key | Meaning |
|---|---|
| `flows.branching` | `true` lets a flow step route on its result with `on_result` and `max_hops` ([Branch on a step result](../workflows/defining-flows.md#branch-on-a-step-result)). Default `false`: a flow that uses `on_result` or has a check step is refused before it starts with `flow.branching_disabled`. |
| `flows.check_steps` | `true` lets a flow have a `check` step, a command Garuda runs whose exit status the flow routes on ([Check steps](../workflows/defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail)); it also needs `branching: true`. Default `false`: a flow with a check step is refused before it starts with `flow.check_steps_disabled`. |

- `branching`, `check_steps`, [`keep_awake`](#flowskeep_awake-in-settingsyaml),
  [`protections`](#flowsprotections-in-settingsyaml) and
  [`orchestrate`](#flowsorchestrate-in-settingsyaml) are the keys read under `flows`; they can be set together. Any other key, or a
  value that is not `true` or `false`, is reported by `garuda doctor` as
  `settings.invalid`; a flow treats it as off (with a warning).
- `garuda.yaml` still parses and checks `on_result` and `check` steps with the
  settings off, so a branching flow never breaks the rest of the file.

## flows.keep_awake (in settings.yaml)

Keeps the machine from sleeping while a flow runs. It is off by default and is
read only from the global settings file (`~/.agent/settings.yaml`, or
`GARUDA_GLOBAL_SETTINGS`). This is not the `flows:` map of flow definitions in
`garuda.yaml`; a `flows` key in a project's `settings.yaml` is not read.

```yaml
# ~/.agent/settings.yaml
flows:
  keep_awake: true
```

| Key | Meaning |
|---|---|
| `flows.keep_awake` | `true` or `false` (default `false`). When `true`, a flow holds a sleep inhibitor: `caffeinate -i -w PID` on macOS, `systemd-inhibit` on Linux. When the tool is missing, Garuda prints one info line and the flow runs normally. |

- `keep_awake`, [`protections`](#flowsprotections-in-settingsyaml),
  [`branching` and `check_steps`](#flowsbranching-in-settingsyaml) and
  [`orchestrate`](#flowsorchestrate-in-settingsyaml)
  are the keys read under `flows`; they can be set together. Each feature checks
  only its own value, so setting them together never makes any of them invalid.
  A key no feature reads, or a value that is not `true`/`false`, is reported by
  `garuda doctor` as `settings.invalid`. A flow treats an invalid value as off
  and never fails because of it.
- `infra_wait` is not a key here: it is set per flow in `garuda.yaml`
  (`flows.<name>.infra_wait`), and under this `flows` entry it is reported as
  unknown.
- `garuda doctor` reports `keep_awake.available` or `keep_awake.unavailable`
  (both informational).
- What holds the inhibitor and when it is released:
  [Keep the machine awake](../workflows/run-watch-resume.md#keep-the-machine-awake).


## flows.protections (in settings.yaml)

One switch for several flow protections. It is off by default and is read only
from the global settings file (`~/.agent/settings.yaml`, or
`GARUDA_GLOBAL_SETTINGS`); a project file cannot turn it on.

```yaml
# ~/.agent/settings.yaml
flows:
  protections: true
```

| Key | Meaning |
|---|---|
| `flows.protections` | `true` or `false` (default `false`). A new flow gets a 30/120-minute silence watchdog on ACP steps, `infra_wait` where a process waits, one automatic retry of a failed read-only step, and an ACP step that repeats one failing tool call is ended, given one fresh harness session, then paused with `flow.step_repeated_failure` (`repeat_watch: false` on the flow or a step turns that off; `repeat_watch: true` turns it on without the switch). The value is recorded per flow and a resume keeps it. An explicit key in the flow always wins. |

See [Protections](../workflows/defining-flows.md#protections-flowsprotections)
for what each launch gets. An invalid value is reported by `garuda doctor`; a
flow treats it as off.

The switch also covers two step results (#1205): a plain step whose turn the harness
cut off at its token or request limit gets one continuation and is never counted as
finished ([cut-off turns](../workflows/long-running-steps.md#cut-off-turns)), and a
step that outputs a `patch` gets Garuda's own `change` measure on its receipt and
`patch_change` in its review packet
([Garuda's diff of a patch](../workflows/prompting.md#garudas-diff-of-a-patch)).

## Native-loop roles in an orchestrate step

The lead and the agents of an [`orchestrate` step](#flows) may run on Garuda's own
loop (`harness: native`), alone or beside external harness roles. What differs:

- **Deadline.** A native session always has one: the step's `limits.deadline_min`,
  or 60 minutes when the step sets none. It is checked between turns, and a session
  still running 2 minutes after it is cancelled. The silence limits do not apply.
- **Parallel sessions.** At most `harnesses.native.max_parallel` native agents run at once.
- **The lead's reply.** A native lead gets two tools, `submit_tasks` and
  `submit_summary` (only `submit_summary` on its last turn). The first accepted
  submission is final and ends the turn: no later call runs, no `task_complete` is
  needed, and no completion check can reject it. A refused submission is
  explained in the same session; an unusable reply still gets the one fresh retry.
  On the last turn a plain reply is taken as the summary.
- **Notes.** When an agent finishes without a `notes` block, Garuda builds its notes
  from its `task_complete` summary and the files it measured as changed. An empty
  summary, a failed session or a malformed block fails the task.
- **MCP servers.** A project server runs in the session's copy, under the trust you
  gave it in the workspace, and only while the copy holds exactly what you trusted
  ([Servers in an orchestrate step](../harness/mcp.md#servers-in-an-orchestrate-step)).
- **Checked and dashboard runs.** With `--check`, `checks:` or a dashboard start, each
  native session runs in its own worker process, which Garuda proves is gone before it
  uses the session's reply or files. The role's configuration is frozen when its session
  starts. A native task that changes one of the files it came from (for example
  `AGENTS.md`, `.agent/settings.yaml` or `.agent/mcp.json`) fails there: change those
  yourself or in a plain `garuda flow run`. Project tools (`load_project_tools: true`) and
  nested collection profiles are not available there; such a session is refused
  (`flow.orchestrate_session_refused`).

!!! warning "A copy is not a sandbox"
    A native agent's `bash`, `grep`, `glob` and `ls` are not confined to its copy:
    with an absolute path they reach whatever your user account can. If a stray write
    changes your real workspace while the step runs, Garuda refuses the final apply,
    so none of the step's changes are applied; it does not undo the stray write.

## Read-only roles in an orchestrate step

A role with `permissions: readonly` or `write_policy: no-edits` can lead an
[`orchestrate` step](#flows) and can take tasks that change no file (`paths: []`),
beside roles that edit. How it is kept from writing depends on where it runs:

| Role runs on | What it needs | What stops a write |
|---|---|---|
| Any external harness, with `harnesses.<id>.confinement.image` | Docker and an image with the harness logged in | Docker mounts the session's copy read-only |
| Claude Code or Codex, with `harnesses.<id>.readonly_without_docker: copy` and no image | Nothing more | [Separation](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier), not confinement: a throwaway copy, the harness's read-only mode, every request denied |
| Garuda's own loop (`harness: native`) | Nothing | Garuda's permission rules deny the write tools and every `bash` command that is not a plain read |

An external harness with neither setting is refused before any session starts
(`workspace.readonly_unenforced`). Cursor, Goose, omp, OpenCode and pi can only
use an image.

- **A read-only lead cannot run tests.** Its copy is read-only in Docker, a separated
  Claude Code session has no shell, and a native one may run only commands that read.
  Give the tests to an agent that is not read-only, or use a lead that is not.
- **Tasks.** The lead is told which agents are read-only. A task that gives one any
  `paths` makes the lead's reply invalid; it gets its one retry with the reason.
- **Web access.** `web: true` on a read-only agent is refused.
- **Checked and dashboard runs.** A read-only native role runs there, and so does one on
  an external harness with a confinement image. Garuda reads such a session's reply only
  after Docker confirms that both containers it used are gone; if it cannot confirm that,
  the flow is quarantined and none of the step's work is applied. Without an image the step
  is refused before anything runs (`flow.orchestrate_unsupported`), and
  `readonly_without_docker: copy` does not help: set an image, use `harness: native`, or
  give the role permissions that may edit its own copy (a task that changes nothing still
  has `paths: []`). When Docker does not answer or the image is not on this host, an
  agent's task fails, and a lead's session stops the step with
  `workspace.readonly_unenforced`: fix it, then resume.
- **Resuming.** A [resume](../workflows/recovery.md#resuming-an-orchestrate-step) keeps
  finished work only while every role stays as it was: making a role read-only or
  editing, or moving it between Docker and the separated tier, runs the step's tasks again.
- **Checks afterwards.** A read-only agent that changed its copy fails its task. Your
  workspace is compared with its state before the step even when there is nothing to
  apply: any change stops the step with `flow.no_edits_changed` and nothing is applied.

!!! warning "Only Docker is a sandbox"
    The separated tier and native roles run on the host. A native role's rules cover
    Garuda's built-in tools, and an `allow` in its `tool_rules` does not lift them, but
    MCP tools and a project's own tools are not covered and can still write. The checks
    above find such a write in the session's copy or in your workspace, and undo nothing
    in your workspace. A write anywhere else is not detected.

## flows.orchestrate (in settings.yaml)

Lets a flow have an [`orchestrate` step](#flows), where a lead role splits the task
across named agents (#1234). It is off by default and is read only from the
global settings file (`~/.agent/settings.yaml`, or `GARUDA_GLOBAL_SETTINGS`); a
`flows` key in a project's `settings.yaml` is not read, so a project cannot turn
it on.

```yaml
# ~/.agent/settings.yaml
flows:
  orchestrate: true
```

| Key | Meaning |
|---|---|
| `flows.orchestrate` | `true` or `false` (default `false`). While it is off, a `garuda.yaml` with an `orchestrate` step is refused when it loads (`config.orchestrate_disabled`) and a flow with one is refused before it starts (`flow.orchestrate_disabled`). An invalid value is reported by `garuda doctor` as `settings.invalid`; Garuda treats it as off. |

## harnesses.managed_versions (in settings.yaml)

Lets Garuda install harness versions side by side and keep the version each
flow started with until that flow ends. It is off by default and is read only
from the global settings file (`~/.agent/settings.yaml`, or
`GARUDA_GLOBAL_SETTINGS`). This is not the `harnesses:` map in `garuda.yaml`;
a `harnesses` key in a project's `settings.yaml` is not read.

```yaml
# ~/.agent/settings.yaml
harnesses:
  managed_versions: true
```

| Key | Meaning |
|---|---|
| `harnesses.managed_versions` | `true` or `false` (default `false`). When `true`, `garuda runtime install ID VERSION` installs and pins a version under `~/.agent/harnesses/`, launches run the pinned copy, and a flow keeps the copies it started with. When `false` or absent, harness lookup is the first copy on `PATH`, as before. |

- Any other key under `harnesses`, or a value that is not `true`/`false`, is
  reported by `garuda doctor` as `settings.invalid`. An invalid value is
  treated as off.
- With it on, `garuda doctor` adds `harness.path_differs_from_pin` (warning)
  or `harness.unpinned` (info) for each checked harness.
- How to use it, and what is not covered yet:
  [Keep the harness version a flow started with](../workflows/recovery.md#keep-the-harness-version-a-flow-started-with).

## runtime.tree_cleanup (in settings.yaml)

Stops the processes an ACP step leaves behind when it ends, even ones that
left the harness's process group (a dev server, a file watcher). It is off by
default and is read only from the global settings file (`~/.agent/settings.yaml`,
or `GARUDA_GLOBAL_SETTINGS`). It is a cleanup guardrail, not proof and not a
sandbox boundary. This is not the `runtimes:` list of harness manifests.

```yaml
# ~/.agent/settings.yaml
runtime:
  tree_cleanup: true
```

| Key | Meaning |
|---|---|
| `runtime.tree_cleanup` | `true` or `false` (default `false`). When `true`, closing an ACP step or session freezes the harness's whole process tree, kills the descendants outside its process group, confirms they are gone, and reports what it found on the step receipt (`tree_cleanup`). Survivors are reported by `garuda doctor`. |

- Any other key under `runtime`, or a value that is not `true`/`false`, is
  reported by `garuda doctor` as `settings.invalid`. Garuda treats an invalid
  value as off.
- With the setting off, nothing walks the process tree and receipts are
  unchanged.
- How it works and what it does not cover:
  [Stop a step's leftover processes](../workflows/run-watch-resume.md#stop-a-steps-leftover-processes).

## Next steps

<div class="grid cards" markdown>

-   :material-account-cog: **Roles**

    ---

    Pick a harness, model and permissions for each job.

    [:octicons-arrow-right-24: Define roles](../workflows/roles.md)

-   :material-sitemap: **Define a flow**

    ---

    Steps, artifacts, reviews, retries and branches, with examples.

    [:octicons-arrow-right-24: Write a flow](../workflows/defining-flows.md)

-   :material-console: **CLI reference**

    ---

    `garuda init`, `config show`, `config check` and every other command.

    [:octicons-arrow-right-24: Look up a command](cli.md#configuration-and-setup)

-   :material-lifebuoy: **Troubleshooting**

    ---

    What `config.invalid` and the other codes mean.

    [:octicons-arrow-right-24: Find a code](troubleshooting.md#setup-and-configuration)

</div>
