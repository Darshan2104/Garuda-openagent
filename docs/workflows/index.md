# Workflows

Run several coding agents as one team: one plans, one builds, one reviews, and your tests decide whether the result counts.

## Before you start

- **Garuda installed** and a Git checkout with at least one commit to work in.
  See [Install and first run](../guides/getting-started.md).
- **At least one harness installed and logged in with its own CLI**: Claude
  Code, Codex, OpenCode or
  [another supported harness](subscriptions.md#what-each-harness-supports).
  Garuda launches the harness over ACP and never reads or stores your vendor
  login. See [Use your subscriptions](subscriptions.md).
- **No API key**, unless a role uses the native harness (`harness: native`).
  That role calls a model directly, so it needs a provider API key or a local
  model.
- **Linux** if you want *checked* flows (`--check`). On macOS a flow runs
  without checks, and you run your tests yourself.
- **Docker and an image you built** only for read-only roles on an external
  harness (see [Read-only roles run in Docker](roles.md#read-only-roles-run-in-docker)).

## What a workflow is

A **workflow** has three parts:

- A **role** is a named job: which harness runs it (Claude Code, Codex and
  others, or the native harness), the exact model, and the most it may do.
- A **step** is one piece of work done by one role, such as "write a plan" or
  "review the change". Each step runs as its own session.
- A **flow** is a fixed list of steps. The steps hand typed results (a plan, a
  patch, a review) to each other, and Garuda records what happened. For work
  you cannot split ahead of time, an [orchestrate step](orchestrate.md) lets a
  lead agent decide the steps as it goes.

Use a workflow when one agent is not enough: when you want one model to plan,
another to code and a third to review, or when a step must work for hours
unattended and pick up where it left off after an interruption.

## How a flow runs

--8<-- "docs/_snippets/flow-stepper.md"

```mermaid
flowchart LR
  plan["plan"] -- "plan" --> build["build"]
  build -- "patch" --> review["review"]
  review -- "changes" --> build
  review -- "approved" --> checks{"checks"}
  checks -- "pass" --> verified(["verified"])
  click plan "defining-flows/" "Defining a flow"
  click build "roles/" "Roles"
  click review "defining-flows/#review-loops" "Review loops"
  click checks "checked-flows/" "Checked flows"
```

1. Garuda gives your task to the first step. The planner answers with a
   **plan**.
2. The coder gets the task and the plan, edits the files and answers with a
   **patch** (a short summary; Garuda adds its own diff).
3. The reviewer reads the plan and the diff. If it requests changes, only the
   build step runs again, up to the limit you set.
4. Your checks (for example your test suite) run last. A review is an opinion;
   only checks make a result **verified**.

## A five-minute first flow

Use this when you have Claude Code and want a reviewed change today. Write two
roles and one flow in your user file, `~/.agent/garuda.yaml`. Both roles run on
Claude Code with different models, so the review is independent:

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto          # a flow step has no one to ask, so it must be able to edit
    approvals:
      allow: ["python -m pytest*"]   # shell commands the coder may run without you
  reviewer:
    harness: claude
    model_id: opus             # differs from the coder: the review is independent
    permissions: smart
    harness_mode: default      # asks before every change; unanswered in a flow, so it cannot edit
flows:
  reviewed-build:
    description: Build, then review; the coder fixes requested changes.
    limits: {silence_min: 30}  # stop a step whose harness is silent for 30 minutes
    steps:
      - id: build
        role: coder
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

Check the file and the harness, then run the flow in your checkout:

```bash
garuda config check --probe
garuda flow list
garuda flow run reviewed-build -t "Add a --version flag with a test"
garuda flow show latest
```

`config check` prints one `[advice]` line for the review step
(`advice.edit_unchecked`). That is expected here: the reviewer is kept from
editing by its ask-first mode, and advice never blocks a run.

`flow run` prints one line per step attempt, the review result, the
verification and a closing JSON line:

```text title="What you should see"
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

`verification: unavailable` means no check ran. On Linux, add
`--check "python -m pytest -q"` to let your tests decide whether the result
counts as verified.

## Pages in this section

### Start here

<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    Run a ready-made plan → build → review flow in a few commands.

    [:octicons-arrow-right-24: Run it](first-flow.md)

-   :material-account-key: **Use your subscriptions**

    ---

    Run workflows on Claude Code, Codex and other coding agents you already
    pay for. No API key.

    [:octicons-arrow-right-24: Connect them](subscriptions.md)

-   :material-hammer-wrench: **Build your own workflow**

    ---

    Go from an empty file to your own roles, steps, review rounds and checks.

    [:octicons-arrow-right-24: Build one](build-your-own.md)

-   :material-text-box-edit: **Create a flow from a description**

    ---

    Say what you want in plain words. `garuda flow new` drafts the flow and
    writes nothing without your yes.

    [:octicons-arrow-right-24: Describe a flow](describe-a-flow.md)

</div>

### Define

<div class="grid cards" markdown>

-   :material-account-group: **Roles**

    ---

    Harness, model, effort, mode, agent, fallbacks and allowed commands.

    [:octicons-arrow-right-24: Roles](roles.md)

-   :material-connection: **Connecting harnesses over ACP**

    ---

    Install, log in and inspect every supported harness, in full detail.

    [:octicons-arrow-right-24: Connect a harness](../guides/external-harnesses.md)

-   :material-file-tree: **Defining a flow**

    ---

    Steps, inputs and outputs, review loops, parallel groups, retries and
    isolation.

    [:octicons-arrow-right-24: Flow reference](defining-flows.md)

-   :material-message-text: **Prompting**

    ---

    Give a step its own instructions and see exactly what each step is told.

    [:octicons-arrow-right-24: Prompting](prompting.md)

-   :material-cog: **Configuration**

    ---

    Every workflow key in `garuda.yaml` in one place.

    [:octicons-arrow-right-24: Configuration](configuration.md)

-   :material-account-network: **Dynamic workflows (orchestrate)**

    ---

    List your agents on any harness and model, give the task, and a lead
    agent decides who does what. Off unless you turn it on.

    [:octicons-arrow-right-24: Orchestrate](orchestrate.md) ·
    [Tutorial](../use-cases/dynamic-workflow.md)

</div>

### Run

<div class="grid cards" markdown>

-   :material-play-circle: **Run, watch and resume**

    ---

    Start a flow, follow it, read its record, answer approvals and resume it.

    [:octicons-arrow-right-24: Run a flow](run-watch-resume.md)

-   :material-timer-sand: **Long-running steps**

    ---

    Let one step work for hours with deadlines, watchdogs, fresh sessions and
    checkpoints.

    [:octicons-arrow-right-24: Long steps](long-running-steps.md)

-   :material-backup-restore: **Recovery**

    ---

    What to do after an interruption, a crash or a usage limit.

    [:octicons-arrow-right-24: Recover](recovery.md)

-   :material-check-decagram: **Checked flows**

    ---

    Make your tests decide whether a flow's result is verified.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

</div>

### Ship

<div class="grid cards" markdown>

-   :material-source-pull: **Publish and follow a pull request**

    ---

    Push an approved worktree flow and send failing CI and review comments
    back to a reviewed round.

    [:octicons-arrow-right-24: Publish](publish-and-follow.md)

-   :material-magnify: **Research flows**

    ---

    Answer a question from the web with a lead that delegates to parallel
    subagents, then cite the sources.

    [:octicons-arrow-right-24: Research](research-flows.md)

</div>

### Ready-made

<div class="grid cards" markdown>

-   :material-package-variant: **Starters and ready-made workflows**

    ---

    Run packaged flows and starters without writing a flow.

    [:octicons-arrow-right-24: Starters](starters.md)

-   :material-view-gallery: **Examples gallery**

    ---

    Copy a runnable example for a common workflow shape.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

To see how workflows relate to the native harness, read
[Harness and workflows together](../guides/harness-and-workflows.md).

## With the native harness

Any role can use `harness: native`, so a step runs on the native harness
instead of an external harness. A native role needs a provider API key or a
local model. Its `model_id` is a provider model string or the name of a model
alias from `~/.agent/settings.yaml`
([Models: in a workflow](../harness/models.md#in-a-workflow)). The step gets
the native harness's tools, permission rules, skills and MCP servers. Native
and external steps mix freely in one flow. See
[The native harness](../harness/index.md) and
[Use the native harness as a role](../guides/external-harnesses.md#use-the-native-harness-as-a-role).

## Limits and gotchas

!!! note "A flow is sequential"
    A parallel group runs read-only reviewers side by side, and a delegate
    step runs web-research workers side by side. Parallel editing inside one
    flow is a delegate step with `mode: edit`
    ([Parallel editing](defining-flows.md#parallel-editing)) or an
    [orchestrate step](orchestrate.md), both off by default. To have several
    agents edit the same files, run separate sessions in their own worktrees
    (`garuda run --bg --isolation worktree`).

!!! warning "A review is not verification"
    Only checks you choose make a result verified; see
    [Checked flows](checked-flows.md).

- A flow step has no person to answer approval requests. A request a harness
  asks in a terminal flow is denied, unless the role's `approvals.allow` list
  covers it. Pick harness modes with that in mind
  ([A role's harness mode](roles.md#a-roles-harness-mode)).
- `garuda flow run` runs in the foreground. For a long flow, start it inside
  tmux or screen ([Run it under tmux](long-running-steps.md#run-it-under-tmux)).

## See also

- How it works: [How a flow runs, step by step](../how-it-works/flow-engine.md).
- [CLI reference](../reference/cli.md#garuda-flow-run): every `garuda flow`
  command and flag.
- [Configuration reference](../reference/configuration.md): every
  `garuda.yaml` key with its type, default and range.
- [Level 5 · Build a team of roles](../use-cases/teams.md) and
  [Ready-to-use workflows](../use-cases/workflows.md): step-by-step tutorials.
- [Troubleshooting](../reference/troubleshooting.md#flow-step-stops): what each
  flow stop code means.
