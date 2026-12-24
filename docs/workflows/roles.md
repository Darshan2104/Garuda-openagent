# Roles

Give each job in a workflow its own harness, exact model and limits, once, in `garuda.yaml`.

A **role** is a named job in `garuda.yaml`: which harness runs it, the exact
model, the reasoning effort and the most it may do. Flows are written in terms
of roles (`planner`, `coder`, `reviewer`, or any name you choose), and
`garuda run --role NAME` runs one task as a role.

Define roles when you use more than one model or harness and want each job to
go to the right one, or when you want a flow step to run with fixed,
reviewable settings rather than command-line flags.

## Quick example

Use this shape when Claude Code plans and reviews and Codex builds. Save it as
`~/.agent/garuda.yaml`:

```yaml title="garuda.yaml"
version: 1
defaults: {role: coder}
roles:
  planner:
    harness: claude
    model_id: opus
    effort: high
    permissions: smart
    harness_mode: default        # Claude Code asks before every change
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    effort: high
    permissions: auto
    fallback: [{harness: claude, model_id: sonnet}]
    approvals:
      allow: ["python -m pytest*"]
  reviewer:
    harness: claude
    model_id: sonnet
    permissions: smart
    harness_mode: default
```

```bash
garuda config check --probe
garuda run --role coder -t "Add input validation to the signup form"
```

`config check --probe` confirms each harness offers the model and mode;
`garuda run --role coder` runs one task as that role. To connect a harness
first, see [Use your subscriptions](subscriptions.md).

## Set up roles with garuda init

`garuda init` looks up which harnesses are on your `PATH` (it runs nothing),
proposes the four standard roles `scout`, `planner`, `coder` and `reviewer`,
shows the file and writes `~/.agent/garuda.yaml` only after you agree:

```bash
garuda init
garuda init --model claude=opus --model codex=gpt-6.2-sol
garuda doctor
```

- All four roles go on Claude Code when it is installed; otherwise they are
  spread over the harnesses it finds, and it says so.
- `--model HARNESS=ID` (repeatable) fills in an exact model id for a harness.
  For the native harness, use `garuda init --model native=YOUR_PROVIDER_MODEL`.
- Without a confinement image, the scout, planner and reviewer are read-only
  by a guardrail, not by Docker: `permissions: smart`, `harness_mode: default`
  and a narrow `approvals.allow` list, so every edit asks and is denied inside
  a flow. With `harnesses.claude.confinement.image` set, rerun `garuda init`
  for confined `no-edits` roles.
- `--yes` confirms without asking. `--project` proposes a *project* file with
  checks from marker files instead; see
  [Project checks and trust](checked-flows.md#project-checks-and-trust).
- `garuda doctor` then checks that each harness your roles use is installed
  and logged in, and prints a fix for every problem.

### Roles and opt-in settings for packaged flows

The four standard roles do not cover every [packaged flow](starters.md#packaged-flows).
`garuda init --flows NAME[,NAME...]` (or `--flows all`) also proposes what the
flows you name need, so `garuda flow run NAME` does not stop on a missing role,
a missing setting or a reviewer that is not independent:

```bash
garuda init --flows split-build-review,research
garuda init --flows all --model claude=sonnet --model claude=opus
```

- **Roles.** `lead`, `researcher` and `citer` for `research` (Claude Code roles
  with `permissions: smart`; without Claude Code, init refuses
  `init.flow_unsupported`), `lead` for `dual-review`, `split-build-review`
  and `orchestrate`,
  and `second-reviewer` and `qa` for the parallel groups of `dual-review` and
  `team-build`, as `permissions: readonly` roles.
- **Independent reviewers.** A reviewer must run as another harness or model
  than every role it reviews (`flow.review_not_independent`). When you give a
  second model for the reviewer's harness (`--model claude=sonnet --model
  claude=opus`), the reviewer gets the second one and every role stays on that
  harness. Otherwise the roles it reviews (`coder`, `planner` for
  `reviewed-plan`, `lead` for `split-build-review` and `orchestrate`) move to another harness
  init found, such as Codex; when one of them must stay on Claude Code
  (`research`'s `lead`), the reviewer moves instead. The output names each
  reviewer's harness and model and the roles it reviews.
- **No independent reviewer possible.** With one harness and one model, init
  says so plainly (`NOT INDEPENDENT`), and those flows still stop before any
  session. The documented `independent: false` waiver appears only as a
  commented-out hint at the end of the file; nothing is waived unless you add
  it yourself.
- **Opt-in settings.** `approvals.signoff_steps: true` for `gated-build` and
  `approvals.parallel_edits: true` for `split-build-review`, each with a comment
  saying what it turns on. Both are user-only, which is why `--flows` does not
  apply to `--project`. `orchestrate` needs `flows: {orchestrate: true}` in your
  user `settings.yaml`, which init never writes: turn it on first, then run init.
- **Read-only roles.** A role that ends up read-only on a harness without a
  [confinement image](#read-only-roles-run-in-docker) is named in a note: a flow
  that uses it is refused before any session (`workspace.readonly_unenforced`).
  The parallel members of `dual-review` and `team-build` always need an image,
  so set `harnesses.claude.confinement.image` and run init again with the
  same `--flows` before running them.

`garuda init` without `--flows` proposes exactly what it did before.

## Role keys

| Key | What it sets |
|---|---|
| `harness` | Required. The runtime: `claude`, `codex`, `opencode`, `cursor`, `pi`, `goose`, `omp`, `native`, or a `runtimes:` id from your settings |
| `model_id` | The exact model id, used as written and never matched loosely. Claude Code takes aliases (`opus`, `sonnet`, `haiku`, `fable`) or full ids; Codex takes ids such as `gpt-6.2-sol`; OpenCode, Cursor, Pi, Goose and omp take none (`role.options_unproven`) |
| `effort` | `minimal`, `low`, `medium` or `high`. Claude Code and Codex offer `low`, `medium` and `high` |
| `permissions` | The ceiling: `readonly`, `smart`, `auto` or `yolo` (most to least restrictive). The stricter of this and the run's own mode applies |
| `write_policy` | `edits` (default) or `no-edits`: the role must not change the workspace, and Garuda checks afterwards |
| `harness_mode` | The harness's own permission mode, such as `default`, `acceptEdits` or `auto` on Claude Code ([below](#a-roles-harness-mode)) |
| `agent` | An [agent definition](../harness/agent-definitions.md) the role runs under (`profile` is the older spelling) |
| `fallback` | Harnesses to try, in order, when the role's own cannot start ([below](#fallbacks)) |
| `approvals.allow` | Shell commands an unattended flow step may run without you ([below](#commands-a-flow-step-may-run-without-you)) |
| `consult` | Roles this role may ask one question each ([below](#consults)) |
| `description` | Free text for people |

Types, defaults and ranges are in [`roles`](../reference/configuration.md#roles).
The file is strict: an unknown key or a bad value is refused with its full
path, such as `roles.coder.effort`, before anything starts.

For an external harness, Garuda sets the model, effort and mode in the
harness (`session/set_config_option`) before the first prompt, and only on an
adapter version where that was proven: Claude Code adapters 0.110.1 and
0.85.0, Codex adapters 2.9.0 and 2.1.1. The harness must offer the exact id in
that session; otherwise the run refuses with `role.model_unavailable` and
lists the models it does offer. A role that sets none of the three can run on
other adapter versions.

## A role's harness mode

An external harness has its own permission modes. `harness_mode` picks one,
and `garuda run --role NAME --harness-mode MODE` overrides it for one run.
Each mode needs a minimum `permissions` level; a mode above the role's
permissions is refused before launch (`role.mode_exceeds_permissions`).

| Needs | Claude Code (`claude`) | Codex (`codex`) |
|---|---|---|
| `readonly` (cannot write) | `default` (asks before every change), `plan` | `read-only` (asks before edits) |
| `smart` (edits the workspace, asks for anything else) | `acceptEdits` | `workspace-write` |
| `auto` (the agent judges what to ask) | `auto` | `agent` |
| `yolo` (approves everything) | `bypassPermissions` | `agent-full-access` |

A role that names no mode gets one from what its step may do:

| The step may | Claude Code | Codex |
|---|---|---|
| Not edit (`no-edits`, or `permissions: readonly`) | `default` | `read-only` |
| Edit with `permissions: smart` | `acceptEdits` | `workspace-write` |
| Edit with `permissions: auto` or `yolo` | `auto` | `agent` |

A flow step answers no approval requests, so whatever a mode asks about is
denied: every edit in `default` or `read-only`, and in Codex `workspace-write`
any command that needs more than its sandbox, such as a test run. That is why
the examples give a coder `permissions: auto` and a planner or reviewer
`harness_mode: default`. Claude Code's `plan` mode stays in plan mode: Garuda
answers its "Approve Plan" request with "keep planning" and returns the plan.

Before the first prompt, the mode the agent reports must need no more than the
run allows, whether Garuda set it or not; otherwise the run refuses with
`role.mode_unenforced`. OpenCode's modes need `auto`, so an OpenCode role needs
`permissions: auto` or `yolo`. Cursor, Goose, oh-my-pi and Pi modes are not
classified, so those roles run only under `permissions: yolo`.

## Commands a flow step may run without you

`approvals.allow` lists shell commands the role's harness may run in an
unattended flow step, so a coder can run its own tests:

```yaml
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
    approvals:
      allow: ["python -m pytest*", "npm test", "npm run lint*"]
```

Garuda allows a request without a person only when all of these hold:

- It is a shell command (ACP tool kind `execute`) whose working directory is
  inside the step's workspace. Edits, deletes, moves, fetches and reads are
  never allowed this way.
- The command holds none of `;` `&` `|` `` ` `` `$` `>` `<` `(` `)` `\` or a
  line break, so `python -m pytest; rm -rf ~` is denied. Parentheses are
  refused because zsh and fish can run a command from inside one word
  (`=(cmd)`, `*(e:'cmd':)`, `(cmd)`); they are denied even inside quotes, so
  `python -m pytest -k "a and (b or c)"` still asks.
- The whole command, trimmed and with whitespace collapsed, matches one
  pattern with shell-glob rules. `npm test` allows exactly `npm test`;
  `python -m pytest*` also allows `python -m pytest -q tests/`.

Anything else is denied, as usual for a flow step. The list holds at most 32
distinct patterns of at most 200 characters, each starting with a literal
program name; `allow: []` allows nothing. Only editing flow steps of ACP roles
use it: never a no-edits step, a read-only role, a parallel group,
`garuda run --role NAME` or the SDK. A project file may only narrow your list
(`config.project_widening` otherwise). Each command allowed this way is
recorded with `decided_by: allow_list` and the pattern that matched.

An allowed test runner runs code from the workspace, which the agent may have
written during the step. Keep patterns narrow and prefer
[`isolation: worktree`](defining-flows.md#isolation-shared-or-worktree) for
long unattended flows.

## Read-only roles run in Docker

There are three ways to keep a role on an external harness from editing. Pick
by how strong the guarantee must be:

| Way | What you write | What it guarantees | Needs |
|---|---|---|---|
| Confined | `permissions: readonly` or `write_policy: no-edits`, and `harnesses.<id>.confinement.image` | Enforced: the step runs in Docker with your workspace mounted read-only | Docker and an image you build |
| Separated | The same role, and `harnesses.<id>.readonly_without_docker: copy` | Separation: the step runs on a throwaway copy and your workspace is compared afterwards. Not confined | Claude Code or Codex; flow steps only; not checked or dashboard-started flows |
| Guardrail | `permissions: smart` with `harness_mode: default` (Claude Code) or `read-only` (Codex), and no `no-edits` | The harness asks before every change, and inside a flow nobody answers, so the change is denied | Nothing |

A native role needs none of these: it uses Garuda's read-only tool guardrail.

On an external harness, a role with `permissions: readonly` or
`write_policy: no-edits` (and any no-edits step) runs only inside a Docker
container that Garuda first proves is confined: your workspace mounted
read-only, a small writable scratch directory, a non-root user with no
capabilities, and no Docker socket, home directory or credentials. Install and
log in to the harness inside an image you build, then name it in your user
file:

```yaml
harnesses:
  claude:
    confinement:
      image: my-claude-acp:latest
      command: [claude-agent-acp]   # optional
      mounts: [/opt/tools]          # optional; absolute paths, mounted read-only
```

Without an image, without Docker, or if the proof fails, the step refuses with
`workspace.readonly_unenforced`; it never falls back to running on the host.
Garuda never pulls the image. Inside the container it approves `execute`,
`read`, `search` and `fetch` requests and denies every other kind. The
container runs as your uid and can read every workspace file you can, so keep
secrets out of a workspace you review this way. Without an image, use the
guardrail shape `garuda init` proposes (`permissions: smart`,
`harness_mode: default`), or opt in to the weaker tier below.

### Read-only steps without Docker: the separated tier

If you have no image, you can choose a second, clearly weaker tier for one
harness in your **user** file (a project file that sets it is refused with
`config.project_widening`):

```yaml
harnesses:
  claude:
    readonly_without_docker: copy    # default: unset (refuse, as above)
```

With it set and **no** `confinement` image for that harness, a read-only flow
step, a terminal reviewer or a parallel review member on that harness:

1. runs on the host against a throwaway detached copy of the workspace snapshot
   (a parallel group's members share the group's one snapshot), never in your
   checkout;
2. runs in the harness's read-only mode with every edit and execute request
   denied (Claude Code `default`, Codex `read-only`), and the mode is confirmed
   before the prompt. On Claude Code the session also asks the adapter to
   remove its file-write and shell tools (`Bash`, `PowerShell`, `Write`,
   `Edit`, `MultiEdit`, `NotebookEdit`) through
   `_meta.claudeCode.options.disallowedTools`; reading and search tools stay;
3. has your workspace compared before and after: a change, even one made by an
   absolute path, stops the flow with `flow.no_edits_changed` and withholds the
   output. A step that changes its own copy fails closed the same way (a group:
   `flow.parallel_changed`). The copy is deleted afterwards;
4. is labelled `separated`, never `confined` or Docker: the step session
   records `readonly_tier: {kind: separated, method: copy, mode}` (the mode
   the agent confirmed, and on Claude Code the `disallowed_tools` it asked to
   remove), the step receipt and review
   record carry `readonly_tier: separated`, `garuda flow show` prints
   `read-only: separated (a throwaway copy, not confined)`, the review approval
   line says the reviewer ran separated, and the dashboard shows a
   `read-only: separated` chip.

```bash
garuda doctor          # readonly.separated: claude: read-only flow steps run separated ...
garuda flow run plan-only -t "map the auth module"
garuda flow show       # plan (attempt 1): done; ...; read-only: separated (a throwaway copy, not confined)
```

This is **separation, not confinement**. The agent can still read any host file
your user can read, and could write outside the workspace (for example in your
home directory). Your workspace is protected only because the step never runs
in it and is compared afterwards. The copy holds tracked files and untracked,
non-ignored files; ignored files (`.env`, build output) are absent, and a
workspace Garuda cannot snapshot (not Git, submodules, sparse checkout) refuses
with `flow.snapshot_unavailable`.

??? note "What each harness can do in the separated tier"

    What each harness can do. This was checked against the installed adapters'
    own sources (claude-agent-acp 0.110.1, codex-acp 2.9.0, OpenCode 2.3.2) on
    2026-12-11; no harness was run live:

    | Harness | Tier with the setting | Mode | What the adapter offers beyond it |
    | --- | --- | --- | --- |
    | Claude Code | copy + write and shell tools removed + ask-first mode + denied requests | `default` | The adapter passes `_meta.claudeCode.options` on `session/new` and `session/load` to the Claude Agent SDK. A separated session sends `disallowedTools` for `Bash`, `PowerShell`, `Write`, `Edit`, `MultiEdit` and `NotebookEdit`; no other session sends `_meta`. The adapter does not echo the request, so the session records what was asked, and the copy and the comparison stay the guarantee. Claude Code's own sandbox covers Bash only and has no single read-only switch. |
    | Codex | copy + Codex's own read-only sandbox + denied requests | `read-only` | `read-only` is Codex's OS sandbox (`readOnly`, no network). Its approval policy stays `on-request`, so escalation requests are asked and Garuda denies them. No option removes the shell or `apply_patch` tools. |
    | OpenCode | refused (`workspace.readonly_unenforced`) | none | `opencode acp` offers its primary agents as modes. The built-in `plan` agent denies edits but not shell, and there is no OS sandbox. A custom agent in config that denies edit and shell could work, but Garuda cannot classify one yet. |

With an image configured the setting has no effect: Docker is used exactly as
above. A checked flow (`--check`) or a dashboard-started flow keeps requiring
Docker for read-only steps and refuses this tier. `garuda doctor` says which
tier each harness that sets it would use.

Not in this version (deferred): `garuda run --mode readonly`, consults and
scenarios still require Docker; OpenCode is refused (a config-defined agent
that denies edit and shell is a candidate); `garuda init` still writes its
guardrail flow copies.

## A role's agent

`agent: careful-coder` runs the role under an
[agent definition](../harness/agent-definitions.md). On a native role it runs
exactly as `garuda run --agent careful-coder` would. An external harness has
its own prompt, skills and memory, so it receives only the definition's
`model.effort`, its `permissions.mode` (combined as the stricter) and its
appended `instructions`, as a labelled block before your first task message.
Any other field refuses by name (`agent.field_unsupported`). The definition's
digest is part of the role's identity on every session.

## Fallbacks

A role's `fallback` list is tried once, before the run starts. Garuda moves on
from the role's harness, or an entry, only when its CLI is not installed
(`harness.cli_missing`), you are logged out (`harness.logged_out`), its quota
is proved exhausted (`harness.limit_reached`), or it no longer offers the
entry's model (`role.model_unavailable`). An entry keeps the role's effort,
permissions, write policy and agent. Once a prompt is sent there is no
fallback. The session records which harness was planned, which ran and why.
`fallback` is user-only: a project file may only remove entries.

## Consults

`consult: [planner]` lets a native role ask another role one read-only
question mid-task through a `consult` tool. Consults work from
`garuda run --role NAME`; flow steps do not offer the tool yet, and an ACP
step whose role has consult targets says so once per attempt
(`consult not offered: consult.transport_unsupported`). See
[Let one role ask another a question](../guides/harness-and-workflows.md#4-let-one-role-ask-another-a-question)
and the [`consults`](../reference/configuration.md#consults) limits.

## Run a single task as a role

```bash
garuda run --role reviewer --no-edits -t "Review the last commit"
garuda run --role coder --harness-mode acceptEdits -t "Fix the failing date test"
```

The role sets the runtime, model, effort and permission ceiling, as the
matching flags would; a `--permission-mode` you pass combines with the ceiling
and the stricter wins. With `defaults: {role: coder}`, every `garuda run` uses
that role unless you pass `--runtime`, `--model` or `--resume … --as`. A role
on an external harness needs the `local` workspace kind
(`role.workspace_unsupported` otherwise). An attended run in a terminal asks
you about each approval request; a headless one denies it. More in
[Run a single task as a role](../guides/harness-and-workflows.md#2-run-a-single-task-as-a-role).

## Check roles before a run

```bash
garuda config show
garuda config check
garuda config check --probe
```

- `config show` prints the effective configuration and where each value came
  from; `--flow NAME` prints one flow, `--json` everything.
- `config check` checks every role and fallback entry without running
  anything: that each model, effort and mode can be set on a proven adapter.
- `--probe` starts each external harness once, without a prompt, in an empty
  scratch folder, sets the model, effort and mode as a launch would, and
  reports what the installed adapter refuses. Read-only roles are not probed,
  because they run in their Docker image. It exits `1` on any error.

This sample was recorded with the older Claude adapter, 0.85.0; a newer adapter
prints its own version and may offer more options.

```text title="What you should see"
[ok] coder: claude haiku — claude 0.85.0 offers mode=acceptEdits, model=haiku
[error] fast-coder: claude haiku — claude 0.85.0: role.option_missing: the agent offers no 'effort' option for model 'haiku' this session
```

## With the native harness

`harness: native` runs the role on Garuda's own loop. `model_id` is a provider
model string (for example `openrouter/deepseek/deepseek-v4-flash-0731`) and
needs that provider's API key; a project file may set one only after
`garuda config trust`. `effort`, `permissions` and `agent` apply exactly as the
matching `garuda run` flags; `harness_mode` and `approvals` do not apply, and a
read-only native role uses Garuda's read-only tool guardrail, not Docker. See
[The native harness](../harness/index.md).

## Limits and gotchas

- Model ids are exact. `role.model_unavailable` means the harness does not
  offer that id on your plan; pick one from the list in the message.
- An effort or mode the model does not offer refuses
  (`role.option_not_applied`) rather than falling back.
- A logged-out harness with no usable fallback refuses before anything starts
  (`harness.logged_out`, exit 2) with the harness's login hint.
- A reviewer must differ from the reviewed role in harness or model, and must
  not be one of its fallbacks or consult targets
  ([Review loops](defining-flows.md#review-loops)).

## Next steps

<div class="grid cards" markdown>

-   :material-account-key: **Use your subscriptions**

    ---

    Install and log in to each harness, then mix them in one flow.

    [:octicons-arrow-right-24: Connect them](subscriptions.md)

-   :material-file-tree: **Defining a flow**

    ---

    Put your roles to work in steps, review loops and parallel groups.

    [:octicons-arrow-right-24: Flow reference](defining-flows.md)

-   :material-hammer-wrench: **Build your own workflow**

    ---

    A step-by-step tutorial from an empty file to your own flow.

    [:octicons-arrow-right-24: Build one](build-your-own.md)

-   :material-cog: **Configuration**

    ---

    Every workflow key in `garuda.yaml` in one place.

    [:octicons-arrow-right-24: Configuration](configuration.md)

</div>

## See also

- [Connecting harnesses over ACP](../guides/external-harnesses.md): install and
  log in to each harness.
- [Configuration](configuration.md) and the
  [Configuration reference](../reference/configuration.md#roles).
- [CLI reference](../reference/cli.md#garuda-init): `garuda init` and
  `garuda config`.
- [Level 5 · Build a team of roles](../use-cases/teams.md#set-up-your-roles).
- [Defining a flow](defining-flows.md).
