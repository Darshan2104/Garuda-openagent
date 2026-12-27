# Examples gallery

Small `garuda.yaml` files you can copy, each with the command to run it and what happens when you do.

<p class="gd-facts" markdown>Before you start: Garuda installed and one harness logged in
([Install and first run](../guides/getting-started.md)) · a Git repository with
at least one commit to run in · no API key, except for the
[native harness example](#native-and-external) and the
[mixed team](#mixed-harness-team)</p>

## Pick an example

<div class="grid cards" markdown>

-   :material-account: **One agent, one role**

    ---

    The smallest file: one role on Claude Code, no flow.

    [:octicons-arrow-right-24: single-agent-claude](#single-agent-claude)

-   :material-account-multiple: **Plan, build and review on two subscriptions**

    ---

    Claude Code plans and reviews, Codex builds.

    [:octicons-arrow-right-24: two-subscriptions](#two-subscriptions)

-   :material-test-tube: **One coder, your tests decide**

    ---

    Run your test command after the build; fix and run again until it passes.

    [:octicons-arrow-right-24: fix-until-green](#fix-until-green)

-   :material-repeat: **A reviewer loop with a round limit**

    ---

    A second model sends the change back, at most twice.

    [:octicons-arrow-right-24: review-loop](#review-loop)

-   :material-eye-outline: **A read-only audit**

    ---

    An agent reads the code and reports findings. It may not change a file.

    [:octicons-arrow-right-24: read-only-audit](#read-only-audit)

-   :material-puzzle-outline: **Native harness beside an external one**

    ---

    A provider model builds on the native harness; Claude Code reviews.

    [:octicons-arrow-right-24: native-and-external](#native-and-external)

-   :material-clock-outline: **A long step that survives usage limits**

    ---

    One step works for hours in its own worktree and continues after a pause.

    [:octicons-arrow-right-24: long-run-worktree](#long-run-worktree)

-   :material-check-decagram: **A checked flow**

    ---

    Your tests run once at the end and decide whether the result is verified.

    [:octicons-arrow-right-24: checked-flow](#checked-flow)

-   :material-source-pull: **Publish a pull request**

    ---

    Push the approved work as a branch and open a pull request.

    [:octicons-arrow-right-24: publish-a-pull-request](#publish-a-pull-request)

-   :material-magnify: **Research the web with several agents**

    ---

    A lead hands questions to parallel workers and writes a cited summary.

    [:octicons-arrow-right-24: research-flow](#research-flow)

-   :material-account-network: **A dynamic team**

    ---

    A lead agent splits the task and decides who does what (`orchestrate`).
    Three teams to copy.

    [:octicons-arrow-right-24: dynamic-teams](#dynamic-teams)

</div>

## At a glance

| Example | Shape | Needs |
|---|---|---|
| [single-agent-claude](#single-agent-claude) | One role, no flow | Claude Code |
| [two-subscriptions](#two-subscriptions) | Plan → build → review, a different harness per step | Claude Code and Codex |
| [fix-until-green](#fix-until-green) | Build → test command ⇄ fix | Claude Code; two settings turned on |
| [review-loop](#review-loop) | Build ⇄ review rounds | Claude Code |
| [read-only-audit](#read-only-audit) | One read-only step | Claude Code; one setting, or Docker and an image |
| [native-and-external](#native-and-external) | Native coder, external reviewer | A provider API key or a local model, and Claude Code |
| [long-run-worktree](#long-run-worktree) | One step for hours in its own worktree | Claude Code; Docker to merge |
| [checked-flow](#checked-flow) | Plan → build → review, then your checks | Claude Code; Linux |
| [publish-a-pull-request](#publish-a-pull-request) | Reviewed build in a worktree, then a pull request | Claude Code, the GitHub CLI, one setting |
| [research-flow](#research-flow) | A lead delegates web research to parallel subagents, then a citation pass | Claude Code with web search and fetch |
| [feature-team](#feature-team) | Dynamic: a lead hands out code, tests and docs, then a review | Claude Code; one setting turned on |
| [mixed-harness-team](#mixed-harness-team) | Dynamic: the same on three harnesses | Claude Code, Codex and a provider API key or a local model; one setting |
| [find-and-fix-team](#find-and-fix-team) | Dynamic: a cheap scout looks, a coder fixes, your tests run | Claude Code; three settings turned on |

More runnable folders are listed under [More example folders](#more-example-folders).

## How to run any example

Every `garuda.yaml` on this page is a **user** file. Save it as
`~/.agent/garuda.yaml`, or merge its `roles` and `flows` into the file you
already have.

<div class="gd-steps" markdown>

1.  **Save the file and check it**

    ```bash
    mkdir -p ~/.agent
    garuda config check
    garuda flow list
    ```

    `garuda config check` reads the file without starting a harness. It prints
    one line per role and `[advice]` lines for weak designs, such as a step
    with no silence limit. `garuda flow list` shows your flow beside the
    packaged ones. The roles and the flow name are the ones in the example you
    saved. For the [review-loop](#review-loop) example they print these lines
    (the packaged flows in the list are left out here):

    ```text title="What you should see (review-loop example)"
    [not-checked] coder: claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
    [not-checked] reviewer: claude opus — settable on a proven adapter; run with --probe to check what the installed harness offers
    [advice] flow reviewed-build, step review: this step may edit and nothing after it reviews or checks the result (a --check on garuda flow run would also cover it, but config check cannot see the command line). Fix: add review: {by: reviewer} on the step, a later check step, or checks: in garuda.yaml (and write_policy: no-edits if the step need not edit). (advice.edit_unchecked)
    reviewed-build           user      2 step(s)  roles: coder, reviewer
    ```

    Advice never blocks a run, and the examples leave some on purpose. The
    usual one is `advice.edit_unchecked`: a reviewer is kept from editing by
    its ask-first mode, not by `write_policy: no-edits`, which on an external
    harness needs Docker or a throwaway copy (see the
    [read-only audit](#read-only-audit)).

2.  **Check the models your plan offers**

    ```bash
    garuda config check --probe
    ```

    `--probe` starts each harness once, without a prompt. It should print
    `[ok]` for every role. `role.model_unavailable` means your plan does not
    offer that model id, so pick another.

3.  **Run it in a practice repository**

    Each example shows its own run command under its file. Use that command:
    the flow name and the task differ from one example to the next. For the
    [review-loop](#review-loop) example, whose flow is `reviewed-build`, the
    whole sequence is:

    ```bash
    garuda starter example reconnect ~/garuda-reconnect
    cd ~/garuda-reconnect
    garuda flow run reviewed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
    garuda flow show latest
    ```

    For another example, replace the `garuda flow run` line with that
    example's command. `garuda starter example` creates a small Git
    repository to practise in.
    Any repository of your own with at least one commit works too.
    Every flag of `garuda flow run` is in the
    [CLI reference](../reference/cli.md#garuda-flow-run).

</div>

!!! tip "Copy from the repository instead"
    The repository's
    [`examples/`](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)
    folder holds several of these as runnable projects, each with a
    `garuda.yaml`, the exact commands and the output to expect. Copy one with
    `cp -n examples/review-loop/garuda.yaml ~/.agent/garuda.yaml`; `cp -n`
    never overwrites an existing file.

## One agent, one role { #single-agent-claude }

Use it to try a [role](roles.md) on its own before you build a flow.
[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/single-agent-claude).

```yaml title="garuda.yaml"
version: 1
defaults: {role: coder}      # `garuda run -t ...` uses this role: no API key needed
roles:
  coder:
    harness: claude          # Claude Code, on your subscription login
    model_id: haiku          # exact Claude Code model id: haiku, sonnet, opus, or a full id
    effort: low
    permissions: smart       # may edit files; other actions ask you (denied with no terminal)
```

```bash
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
garuda sessions show latest
```

**What happens:** one Claude Code session answers the task, and
`garuda sessions show latest` prints its record.

## Plan, build and review on two subscriptions { #two-subscriptions }

Use it when you pay for both Claude Code and Codex and want one to check the
other: Claude Code plans and reviews, Codex builds.

```yaml title="garuda.yaml"
version: 1
roles:
  planner:
    harness: claude
    model_id: sonnet
    permissions: smart
    harness_mode: default    # asks before every change; unanswered in a flow, so it cannot edit
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    effort: high
    permissions: auto        # an unattended flow step must be able to edit
    approvals:
      allow: ["python -m pytest*"]   # commands the coder may run without you
  reviewer:
    harness: claude
    model_id: opus           # another harness than the coder, so the review is independent
    permissions: smart
    harness_mode: default
flows:
  two-subscriptions:
    description: Claude Code plans, Codex builds, Claude Code reviews.
    limits: {silence_min: 30}          # stop a step whose harness is silent for 30 minutes
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}   # one more build round if changes are requested
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

```bash
garuda flow run two-subscriptions -t "Add a /health endpoint that returns the app version, with a test"
```

**What happens:** the planner writes a plan, Codex builds from it, and the
reviewer approves or sends its findings back to Codex once.

```text title="What you should see"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
```

To swap the harnesses, change each role's `harness` and `model_id`; the flow
stays the same. [Use your subscriptions](subscriptions.md) covers logins, and
[Worked example: Codex and Claude](../use-cases/codex-and-claude.md) runs
every packaged flow this way.

## One coder, your tests decide { #fix-until-green }

Use it for "make the tests pass": one coder builds, Garuda runs your test
command, and a failure goes back to the coder with the test output, at most
three times. A [check step](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail)
starts no agent and works on macOS and Linux. It needs two settings turned on
in your user settings file first:

```yaml title="~/.agent/settings.yaml"
flows:
  branching: true
  check_steps: true
```

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
flows:
  fix-until-green:
    description: Build, run the tests, fix what fails, run them again.
    limits: {silence_min: 30}
    steps:
      - {id: build, role: coder, outputs: [patch]}
      - id: test
        check: {run: "python -m pytest -q", timeout_min: 20}
        outputs: [findings]                # Garuda's record of the run
        on_result: {check.failed: fix}     # tests failed: run fix
        max_hops: 3                        # at most three fix rounds
      - id: fix
        role: coder
        inputs: [findings]
        outputs: [patch]
        on_result: {done: test}            # then run the tests again
```

```bash
garuda flow run fix-until-green -t "Fix the failing test in tests/test_retry.py"
garuda flow show latest
```

**What happens:** the flow ends when the test command exits 0. `flow show`
prints the path it took, for example
`path: build#1 -done-> test#1 -check.failed-> fix#1 -done-> test#2 ...`. After
three failed rounds it stops with `flow.max_hops_reached`, and
`garuda flow resume latest` gives it one more.

!!! note
    A check step routes the flow. It is not verification: only a
    [checked flow](#checked-flow) can make a result **verified**.

## A reviewer loop with a round limit { #review-loop }

Use it for any change you want a second model to look at before you do.
[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/review-loop).

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]   # commands the coder may run without you
  reviewer:
    harness: claude
    model_id: opus
    permissions: smart
    harness_mode: default    # asks before every change; unanswered in a flow, so it cannot edit
flows:
  reviewed-build:
    description: Build, then review; the coder fixes requested changes, up to three rounds in all.
    limits: {silence_min: 30}          # stop a step whose harness is silent for 30 minutes
    steps:
      - id: build
        role: coder
        outputs: [patch]
        review: {by: reviewer, max_rounds: 2}   # 0-10; 2 means up to 3 build rounds
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

```bash
garuda flow run reviewed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

**What happens:** this is the smallest [review loop](defining-flows.md#review-loops).
The Opus reviewer is independent of the Sonnet coder. With `max_rounds: 2`
the coder gets up to three build rounds. If the last round still requests
changes, the flow stops with `flow.review_changes_requested` (exit 3).

## A read-only audit { #read-only-audit }

Use it to get a report on existing code (a security review, a map of a
module) with a guarantee that the flow stops if the agent changes anything.

```yaml title="garuda.yaml"
version: 1
harnesses:
  claude:
    readonly_without_docker: copy    # run read-only steps on a throwaway copy, without Docker
roles:
  auditor:
    harness: claude
    model_id: opus
    permissions: smart
    write_policy: no-edits           # this role may not change files
flows:
  audit:
    description: Read the code and report findings. Nothing is changed.
    limits: {silence_min: 30}
    steps:
      - {id: audit, role: auditor, write_policy: no-edits, outputs: [findings]}
```

```bash
garuda flow run audit -t "Review the login and session code for security problems. List each finding with its file and line."
garuda flow show latest
```

**What happens:** the auditor works on a throwaway copy of your workspace with
its write and shell tools removed, and Garuda compares your workspace before
and after. `flow show` prints
`read-only: separated (a throwaway copy, not confined)`. A change stops the
flow with `flow.no_edits_changed`.

!!! warning "Separated is not confined"
    `readonly_without_docker: copy` protects your workspace, not the rest of
    your machine. For the stronger tier, build a Docker image with the harness
    logged in and name it in `harnesses.claude.confinement.image` instead; see
    [Read-only roles run in Docker](roles.md#read-only-roles-run-in-docker).
    A checked flow and a dashboard flow always need the image.

## Native harness beside an external one { #native-and-external }

Use it when you want a cheap provider model to do the building on Garuda's
[native harness](../harness/index.md) and a subscription model to review it.

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: native          # the native harness; needs the provider's API key
    model_id: openrouter/deepseek/deepseek-v4-flash-0731
  reviewer:
    harness: claude          # Claude Code, on your subscription login
    model_id: opus
    permissions: smart
    harness_mode: default
flows:
  native-build:
    description: A provider model builds on the native harness; Claude Code reviews.
    limits: {silence_min: 30}          # applies to the external reviewer
    steps:
      - id: build
        role: coder
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

```bash
export OPENROUTER_API_KEY=YOUR_KEY
garuda flow run native-build -t "Add a --dry-run flag to the export command, with a test"
```

**What happens:** the build step runs on the native harness with the provider
model, and Claude Code reviews the change. A native role needs a provider API
key or a local model. Its `model_id` is a provider model string (use one your
provider offers) or the name of a model alias from `~/.agent/settings.yaml`
([Models: in a workflow](../harness/models.md#in-a-workflow)).

!!! note "What differs for a native role"
    `harness_mode` and `approvals` apply to external harnesses only, so leave
    them out. A native step cannot be a `long_run` step, and its outputs must
    be inside the final summary the agent gives when it completes. See
    [With the native harness](defining-flows.md#with-the-native-harness).

## A long step that survives usage limits { #long-run-worktree }

Use it for an overnight build or a large port that you will not watch.
[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/long-run-worktree).

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]
flows:
  overnight:
    description: One long build step in an isolated worktree, with time and silence limits.
    isolation: worktree        # your checkout is untouched until you merge
    infra_wait: true           # wait and run the step again after a network or provider failure
    limits: {silence_min: 30}  # every step: stop after 30 minutes with no output
    steps:
      - id: build
        role: coder
        outputs: [summary]
        limits: {deadline_min: 600, tool_silence_min: 120}
        long_run:
          max_hours: 8           # whole budget for the step
          session_turns: 15      # start a fresh harness session after 15 turns...
          session_hours: 2       # ...or after 2 hours
          max_turns: 150
          no_progress_turns: 3   # pause after 3 turns with no measurable change
```

```bash
garuda recovery enable
garuda flow run overnight -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests for every transition"
garuda flow show latest
```

**What happens:** the coder works turn after turn in its own worktree, with a
fresh session every 15 turns or 2 hours
([`long_run`](long-running-steps.md#long-steps-the-turn-loop) and
[`limits`](long-running-steps.md#step-limits)). When Claude Code hits its
usage limit the flow stops with `flow.quota_wait`, and the hourly job that
`garuda recovery enable` installed continues it after the reset
([Recovery](recovery.md#usage-limits)). Run `garuda recovery enable` before
you start the flow: only flows started after it are covered.

Merge the result with a checked, Docker-run merge, then remove the
[worktree](long-running-steps.md#worktree-isolation-and-checkpoints):

```bash
garuda sessions merge FLOW_ID --check "python -m pytest -q -p no:cacheprovider" --image my-checks
garuda sessions remove-worktree FLOW_ID
```

The default check image has no pytest, so the folder's README builds
`my-checks` first. The merge mounts the checkout read-only, so
`-p no:cacheprovider` stops pytest from trying to write its cache.

## A checked flow { #checked-flow }

<span class="gd-pill">Linux only</span>

Use it when the result must pass a bar you stand behind: your test command
runs once after every step and review has settled, and only it can make the
result **verified**.

```yaml title="garuda.yaml"
version: 1
roles:
  planner:
    harness: claude
    model_id: sonnet
    permissions: smart
    harness_mode: default
  coder:
    harness: claude
    model_id: opus
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]
  reviewer:
    harness: claude
    model_id: sonnet
    permissions: smart
    harness_mode: default
flows:
  checked-build:
    description: Plan, build and review; your checks decide verification.
    limits: {deadline_min: 90, silence_min: 30}   # a checked step that may pass one hour needs a deadline
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

```bash
garuda flow run checked-build -t "Add a --version flag" --check "python -m pytest -q"
```

**What happens:** each step runs in a supervised worker, then the check runs
against the final workspace.

```text title="What you should see"
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: passed (user-request)
```

On macOS the command refuses with `flow.verification_unavailable` before any
step starts; run the flow without `--check` and run your tests yourself. To
check every run instead of one, list the command under `checks:` in the file;
see [Checked flows](checked-flows.md).

## Publish a pull request { #publish-a-pull-request }

Use it when the approved work should go to GitHub as a pull request, not into
your checkout. Publishing is off until your user settings file turns it on,
and it needs the [GitHub CLI](https://cli.github.com/) logged in.

```yaml title="~/.agent/settings.yaml"
publish:
  enabled: true
  remote: origin
```

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
  reviewer:
    harness: claude
    model_id: opus
    permissions: smart
    harness_mode: default
flows:
  build-for-pr:
    description: A reviewed build in its own worktree, ready to publish.
    isolation: worktree        # publish needs a worktree flow
    limits: {silence_min: 30}
    steps:
      - id: build
        role: coder
        outputs: [patch]
        review: {by: reviewer, max_rounds: 2}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

```bash
garuda flow run build-for-pr -t "Fix the rounding error in the invoice total, with a test"
garuda flow publish latest
garuda flow follow latest --once
```

**What happens:** `flow publish` prints exactly what it will push, asks
`[y/N]`, pushes the branch `garuda/<flow id>` and opens the pull request.
`flow follow` reads the pull request once; a failing required check or a
comment from an allowed author starts a reviewed round. Garuda never merges a
pull request. See [Publish and follow a pull request](publish-and-follow.md).

## Research the web with several agents { #research-flow }

Use it for a question that splits into parts that can be looked up
independently. The flow itself is packaged, so this file defines only its
three roles.
[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/research-flow).

```yaml title="garuda.yaml"
version: 1
roles:
  lead:
    harness: claude
    model_id: opus           # plans, writes each worker's task and the summary
    permissions: smart
  researcher:
    harness: claude
    model_id: sonnet         # one per task: a cheaper model for the many sessions
    permissions: smart
  citer:
    harness: claude
    model_id: sonnet         # matches the summary's claims to sources in the notes
    permissions: smart
harnesses:
  claude:
    max_parallel: 4          # lets a round's four workers run together
```

```bash
garuda flow run research -t "How do the EU AI Act's obligations for general-purpose AI models differ from the US approach as of 2026?"
```

**What happens:** the packaged [`research` flow](research-flows.md) runs: the
lead hands tasks to the workers, they search the web at the same time, and a
citation pass adds sources to the summary. It does not use the practice
repository: run it in any small directory (a Git repository is not needed),
from a terminal and without `--check` (a checked run or a dashboard start needs
`approvals.owned_delegate: true`).

!!! warning "Cost"
    A research run starts many sessions and costs many times a single run; see
    [Cost](research-flows.md#cost).

## Dynamic teams { #dynamic-teams }

In these three flows you list the agents and a **lead** decides, turn by turn,
who does what. New to this? Follow
[Build a dynamic workflow](../use-cases/dynamic-workflow.md) first. Every key is
explained in [Dynamic workflows](orchestrate.md).

Dynamic workflows are off by default. Turn them on in your user settings file:

```yaml title="~/.agent/settings.yaml"
flows:
  orchestrate: true
```

!!! warning "Cost"
    A team costs about 3 to 10 times one agent, because every session starts with
    its own context ([Cost](orchestrate.md#cost)). When the task fits in one agent
    session, use `garuda run`. When you already know the steps, use a fixed flow
    such as [review-loop](#review-loop).

### Feature, tests and docs { #feature-team }

Use it for a feature whose code, tests and docs are separate files, each large
enough to be a job of its own.

```yaml title="garuda.yaml"
version: 1
roles:
  lead:
    harness: claude
    model_id: sonnet
    permissions: smart
    approvals:
      allow: ["python -m pytest*"]     # the lead may run the tests in its copy
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto                  # nobody answers requests during the step
    approvals:
      allow: ["python -m pytest*"]     # your test command
  reviewer:
    harness: claude
    model_id: opus                     # not a model the lead or an agent uses
    permissions: smart
    harness_mode: default
flows:
  feature-team:
    description: A lead splits a feature between code, tests and docs; another model reviews it.
    limits: {silence_min: 30}          # stop a session that is silent for 30 minutes
    steps:
      - id: solve
        orchestrate:
          lead: lead
          agents:
            coder:  "Writes and changes code. Touch only the files you are given."
            tester: {role: coder, prompt: "Writes tests and runs them. Report failures with the output."}
            writer: {role: coder, prompt: "Updates the README and docs to match the change."}
          max_rounds: 3
          max_parallel: 3
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [summary], outputs: [review]}
```

```bash
garuda flow run feature-team -t "Add CSV export to the reports page, with tests and docs"
garuda flow show latest
```

**What happens:** the lead gives tasks to up to three agents at a time, for at most
three rounds. Garuda applies the accepted changes to your checkout once, and the
reviewer reads the diff. If it asks for changes, the team works once more with its
findings.

**Cost compared with one agent:** at most 17 sessions for one pass of the team, and
at most 17 more if the reviewer asks for changes. Each review is one more session.
To spend less, lower `max_rounds` and `max_parallel`.

### A team on mixed harnesses { #mixed-harness-team }

Use it when you want each job on the harness that suits it, or want to spread the
work over several accounts: Claude Code leads, Codex writes the code and the tests,
and Garuda's own agent writes the docs on a cheap provider model.

```yaml title="garuda.yaml"
version: 1
roles:
  lead:
    harness: claude                    # Claude Code plans and hands out the work
    model_id: opus
    permissions: smart
  coder:
    harness: codex                     # Codex writes the code and the tests
    model_id: gpt-6.2-sol
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]
  writer:
    harness: native                    # Garuda's own agent; needs the provider's API key
    model_id: openrouter/deepseek/deepseek-v4-flash-0731
    permissions: smart
  reviewer:
    harness: codex
    model_id: gpt-5.6-sol              # not a model the lead or an agent uses
    permissions: smart
    harness_mode: read-only
flows:
  mixed-orchestra:
    description: Claude Code leads, Codex codes, a native agent writes the docs.
    limits: {silence_min: 30}          # applies to the external harnesses
    steps:
      - id: solve
        orchestrate:
          lead: lead
          agents:
            coder:  "Writes and changes code. Touch only the files you are given."
            tester: {role: coder, prompt: "Writes tests and runs them. Report failures with the output."}
            writer: "Updates the README and docs to match the change."
          max_rounds: 2
          max_parallel: 3
        review: {by: reviewer, max_rounds: 0}   # one review, no second try
      - {id: review, role: reviewer, inputs: [summary], outputs: [review]}
```

```bash
export OPENROUTER_API_KEY=YOUR_KEY
garuda config check --probe
garuda flow run mixed-orchestra -t "Add rate limiting to the public API, with tests and docs"
```

**What happens:** `garuda flow show latest` names the harness and model of every
task. The reviewer is another Codex model than the coder, so the review is
independent. With `max_rounds: 0` a review that asks for changes stops the flow
(`flow.review_changes_requested`), and the team's work stays in your checkout.

**Cost compared with one agent:** at most 13 sessions, shared between two
subscriptions and one API key. The Claude Code account pays only for the lead.

No API key? Point `model_id` at a [local model](../harness/models.md#use-a-local-model),
or run the writer on `harness: claude` with `model_id: sonnet` and
`permissions: auto`. For a team with Pi in it, see
[three harnesses in one team](orchestrate.md#example-three-harnesses-in-one-team).

### Find the cause, then fix it { #find-and-fix-team }

Use it when you do not know yet which files are wrong, so you cannot write the
steps in advance. A scout on a cheaper model reads, a coder fixes what it found,
and your own tests run at the end. The test run is a
[check step](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail),
which needs two more settings:

```yaml title="~/.agent/settings.yaml"
flows:
  orchestrate: true
  branching: true
  check_steps: true
```

```yaml title="garuda.yaml"
version: 1
roles:
  lead:
    harness: claude
    model_id: sonnet
    permissions: smart
  scout:
    harness: claude
    model_id: haiku                    # a cheaper model for the reading
    permissions: smart
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]     # your test command
flows:
  find-and-fix:
    description: A cheap scout looks, a coder fixes, then your tests run.
    limits: {silence_min: 30}
    steps:
      - id: solve
        orchestrate:
          lead: lead
          agents:
            scout: "Reads code and reports what it finds with file:line. Never changes a file."
            coder: "Fixes one cause at a time. Touch only the files you are given. Run the tests."
          max_rounds: 2
          max_parallel: 2
      - {id: tests, check: {run: "python -m pytest -q", timeout_min: 20}}
```

```bash
garuda flow run find-and-fix -t "Some orders are exported twice. Find out why, fix it, and add a test"
```

**What happens:** the lead can send the scout first and pass its notes to the coder
in the next round. If the tests fail at the end, the flow stops with
`flow.check_failed` and the changes stay in your checkout for you to look at. Run
this flow from a terminal without `--check`: a flow with a check step does not run
checked or from the dashboard.

**Cost compared with one agent:** at most 10 sessions, some of them on the cheaper
model. The test run starts no agent.

## More example folders

These folders in the repository are runnable as they are. Each README has the
`garuda.yaml`, the commands and the output to expect.

### plan-build-review

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/plan-build-review).
Fable plans, Opus builds, Fable reviews; one extra review round; your tests
decide verification. The planner and reviewer cannot edit because their
harness mode asks before every change and a flow step answers nothing.
[Your first flow](first-flow.md) walks through it line by line.

```bash
garuda flow run plan-build-review-local -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
```

### parallel-review

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/parallel-review).
A coder builds; `security` (Opus) and `tests` (Sonnet) review the result at
the same time as a [parallel group](defining-flows.md#parallel-groups); a lead
merges both sets of findings. External parallel members must be
`permissions: readonly`, so it needs Docker and an image with
`claude-agent-acp` installed and logged in, named in
`harnesses.claude.confinement.image`. Run it without `--check`: a checked flow
refuses parallel groups unless `approvals.owned_shapes: true` is set.

```bash
garuda flow run fan-out-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

To read one member only, a later step can ask for
`inputs: [{type: findings, from: "audit:security"}]`.

### mixed-harnesses

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/mixed-harnesses).
Claude Code plans (Sonnet) and reviews (Opus); OpenCode builds with the model
from its own configuration, so its role has no `model_id` and needs
`permissions: auto`. A comment shows the same coder on Codex. A Claude
reviewer of an OpenCode coder is always independent.

```bash
garuda runtime inspect opencode
garuda flow run mixed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

### dashboard-flow

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/dashboard-flow).
A reviewed build to start, watch, approve and resume from the dashboard's
Flows page. The coder has `permissions: auto`, so the dashboard needs a
matching ceiling:

```bash
garuda web --allow-workspace ~/garuda-reconnect --max-permission auto
```

The reviewer's approval requests appear on the page; answer within 5 minutes.
A flow started there is resumed only there (`flow.operation_managed` from the
CLI). See [Watch in the dashboard](run-watch-resume.md#watch-in-the-dashboard).

## With the native harness

None of the examples needs an API key, except
[native-and-external](#native-and-external) and
[mixed-harness-team](#mixed-harness-team). To try a step of any other
example on the native harness, change that role to `harness: native`. Its
`model_id` is a provider model string or the name of a model alias from
`~/.agent/settings.yaml`, and the role needs the provider's API key or a local
model. Drop `harness_mode` and `approvals`, which apply to external harnesses
only, and do not use it for the `long_run` step. See
[The native harness](../harness/index.md).

## Limits and gotchas

- The [dynamic teams](#dynamic-teams) have no example folder. Their files were
  checked with `garuda config check`, not run with real models.
- The example folders were run end to end on Garuda's fake harness in its test
  suite; the outputs in the READMEs come from those runs or from real runs
  where stated. Model names depend on your plan.
- A configured `checks:` key in your `garuda.yaml` makes every flow checked,
  which breaks `fix-until-green` and `find-and-fix-team`. It also breaks
  `parallel-review` unless `approvals.owned_shapes` is on, and `research-flow`
  unless `approvals.owned_delegate` is on.
- One user file holds all your roles. Two examples that define a `coder`
  differently cannot both be pasted whole: keep one `coder`, or rename one.

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    The plan, build and review example, explained line by line.

    [:octicons-arrow-right-24: Start](first-flow.md)

-   :material-file-tree: **Defining a flow**

    ---

    Every key a step can take: inputs, review loops, branching, isolation.

    [:octicons-arrow-right-24: Read](defining-flows.md)

-   :material-package-variant: **Ready-made flows**

    ---

    Eleven packaged flows that run on your roles, with no flow to write.

    [:octicons-arrow-right-24: Pick one](starters.md)

-   :material-language-python: **Python SDK examples**

    ---

    Run the same flows from a Python program.

    [:octicons-arrow-right-24: Open](../sdk/examples.md)

</div>
