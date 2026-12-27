# Build your own workflow

Go from an empty `garuda.yaml` to your own flow: a coder, an independent reviewer, a limit on review rounds, and your own tests as the final check.

You build the file one small change at a time and check it after each change.
Nothing here calls a model until step 7.

```mermaid
flowchart LR
  task(["your task"]) --> build["build<br/>coder"]
  build -- "patch" --> review["review<br/>reviewer"]
  review -- "changes requested<br/>(at most 2 more rounds)" --> build
  review -- "approved" --> checks{"your check<br/>python -m pytest -q"}
  checks -- "pass" --> done(["verified"])
```

!!! tip "Fixed steps or a dynamic team?"
    This page builds a flow with **fixed steps**: you decide the order. If you
    would rather list a few agents and let a lead agent decide who does what, build
    a **dynamic workflow** (an `orchestrate` step) instead. It suits large tasks
    with independent parts and costs several times more.
    [Which one fits?](../overview/choose-your-path.md#fixed-steps-or-a-dynamic-team) ·
    [Build a dynamic workflow](../use-cases/dynamic-workflow.md)

!!! tip "Rather describe it than write it?"
    `garuda flow new "what you want"` drafts a flow for you and shows it before
    anything is written. [Create a flow from a description](describe-a-flow.md).

## Before you start

- Garuda installed, and one harness installed and logged in: Claude Code or
  Codex. [Use your subscriptions](subscriptions.md) shows how.
- A Git checkout with at least one commit. To practise, make the small example
  repository:

    ```bash
    garuda starter example reconnect ~/garuda-reconnect
    cd ~/garuda-reconnect
    ```

- Python with pytest, so that `python -m pytest -q` works in the project.
  Stock macOS has no `python` command: use the project's virtual environment
  or adjust the command.
- About 15 minutes, plus the agents' time when you run the flow.

## Build it step by step

<div class="gd-steps" markdown>

1.  **Create the file**

    Your roles and flows live in your user file, `~/.agent/garuda.yaml`.
    Start with one line:

    ```bash
    mkdir -p ~/.agent
    ```

    ```yaml title="garuda.yaml"
    version: 1
    ```

    !!! tip "Let `garuda init` write a starting file"
        `garuda init` looks for harnesses on your `PATH`, proposes four
        standard roles (`scout`, `planner`, `coder`, `reviewer`), shows the
        file and asks before it writes. An existing file is backed up first.

        | Option | What it does |
        |---|---|
        | `--model HARNESS=ID` | Sets an exact model for a harness, for example `--model claude=sonnet`. Repeatable |
        | `--flows NAME[,NAME...]` | Also proposes the roles and opt-in settings those packaged flows need (`all` for every one). A second `--model` for the same harness is then the reviewer's |
        | `--yes` | Writes without asking |
        | `--project` | Proposes a *project* file with checks found from files such as `pyproject.toml` |

        This page writes the file by hand, so you see what every line does.

2.  **Define two roles**

    A **role** is a named job: a harness, an exact model and the most it may
    do. Add a coder that may edit and a reviewer that may not.

    === "Claude Code"

        ```yaml title="garuda.yaml" hl_lines="2-13"
        version: 1
        roles:
          coder:
            harness: claude
            model_id: sonnet
            permissions: auto          # an unattended step must be able to edit
            approvals:
              allow: ["python -m pytest*"]   # tests the coder may run
          reviewer:
            harness: claude
            model_id: opus             # another model than the coder
            permissions: smart
            harness_mode: default      # asks before every change, so it cannot edit in a flow
        ```

    === "Codex"

        ```yaml title="garuda.yaml" hl_lines="2-13"
        version: 1
        roles:
          coder:
            harness: codex
            model_id: gpt-6.2-sol
            permissions: auto          # an unattended step must be able to edit
            approvals:
              allow: ["python -m pytest*"]   # tests the coder may run
          reviewer:
            harness: codex
            model_id: gpt-5.6-sol      # another model than the coder
            permissions: smart
            harness_mode: read-only    # asks before every edit, so it cannot edit in a flow
        ```

    Four things to notice:

    - **`permissions: auto` on the coder.** Nobody answers approval requests
      inside a flow, so a request the harness asks is denied. `auto` lets the
      harness decide what to ask.
    - **`approvals.allow`** lists shell commands the coder may run anyway.
      Change the pattern to your own test command.
    - **The reviewer uses another model.** A reviewer on the same harness and
      model as the coder is refused (`flow.review_not_independent`).
    - **The reviewer's `harness_mode`** makes the harness ask before every
      change. Nobody answers inside a flow, so the reviewer cannot edit.

    The rest of this page shows the Claude Code file. With Codex, keep your
    two role blocks and add the same `flows:` section.

3.  **Write the first step**

    A **flow** is a named list of steps. Start with one step that the coder
    does. `outputs: [patch]` says the step ends with a summary of its change.

    ```yaml title="garuda.yaml" hl_lines="14-20"
    version: 1
    roles:
      coder:
        harness: claude
        model_id: sonnet
        permissions: auto          # an unattended step must be able to edit
        approvals:
          allow: ["python -m pytest*"]   # tests the coder may run
      reviewer:
        harness: claude
        model_id: opus             # another model than the coder
        permissions: smart
        harness_mode: default      # asks before every change, so it cannot edit in a flow
    flows:
      feature:
        description: Build one small feature.
        steps:
          - id: build
            role: coder
            outputs: [patch]
    ```

    `garuda config check` on this file prints an `[advice]` line about a
    missing silence limit (`advice.no_silence_limit`). That is expected until
    step 5 adds the limit; advice never blocks a run.

4.  **Add a review round with a limit**

    Add a last step for the reviewer, and put `review` on the build step.
    When the reviewer requests changes, only the build step runs again with
    the findings. `max_rounds: 2` allows that at most twice.

    ```yaml title="garuda.yaml" hl_lines="16 21-25"
    version: 1
    roles:
      coder:
        harness: claude
        model_id: sonnet
        permissions: auto          # an unattended step must be able to edit
        approvals:
          allow: ["python -m pytest*"]   # tests the coder may run
      reviewer:
        harness: claude
        model_id: opus             # another model than the coder
        permissions: smart
        harness_mode: default      # asks before every change, so it cannot edit in a flow
    flows:
      feature:
        description: Build one small feature, then review it.
        steps:
          - id: build
            role: coder
            outputs: [patch]
            review: {by: reviewer, max_rounds: 2}
          - id: review
            role: reviewer
            inputs: [patch]
            outputs: [review]
    ```

    - `review.by` names the role of the flow's **last** step, which must
      output `review`.
    - `inputs: [patch]` gives the reviewer the coder's summary and Garuda's
      own diff of the change.
    - If the reviewer still wants changes after the last round, the flow
      stops with `flow.review_changes_requested`.

5.  **Add a limit and your own check**

    Two additions make the flow safe to leave alone.

    First, a silence limit, so a harness that hangs cannot keep the flow
    waiting for ever:

    ```yaml title="garuda.yaml" hl_lines="4"
    flows:
      feature:
        description: Build one small feature, then review it.
        limits: {silence_min: 30}  # stop a step whose harness is silent for 30 minutes
        steps:
          - id: build
            role: coder
            outputs: [patch]
            review: {by: reviewer, max_rounds: 2}
          - id: review
            role: reviewer
            inputs: [patch]
            outputs: [review]
    ```

    Second, your own check command. A review is an opinion; a **check** is a
    command you choose, and only checks make the result **verified**.

    === "Linux"

        Pass the command when you run the flow (step 7):

        ```text
        --check "python -m pytest -q"
        ```

        A flow with a check is a *checked flow*. Each step then runs in its
        own supervised worker, and a step that runs past one hour without
        `limits.deadline_min` is stopped
        ([Step limits](long-running-steps.md#step-limits)).

        To require it for every run in one repository, put it in a *project*
        `garuda.yaml` at the repository root and trust that file (again after
        every edit of it):

        ```yaml title="garuda.yaml (in the repository)"
        version: 1
        checks:
          - "python -m pytest -q"
        ```

        ```bash
        garuda config trust
        ```

    === "macOS"

        Checked flows need Linux. On macOS, run the flow without `--check`
        and run your tests yourself afterwards. The coder can still run them
        during its step, because `approvals.allow` covers
        `python -m pytest*`.

    More in [Checked flows](checked-flows.md).

6.  **Validate the file offline**

    Three commands read the file without starting a harness or sending a
    prompt:

    ```bash
    garuda config check
    garuda flow list
    garuda config show --flow feature
    ```

    ```text title="What you should see"
    [not-checked] coder: claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
    [not-checked] reviewer: claude opus — settable on a proven adapter; run with --probe to check what the installed harness offers
    [advice] flow feature, step review: this step may edit and nothing after it reviews or checks the result (a --check on garuda flow run would also cover it, but config check cannot see the command line). Fix: add review: {by: reviewer} on the step, a later check step, or checks: in garuda.yaml (and write_policy: no-edits if the step need not edit). (advice.edit_unchecked)
    ```

    - `[not-checked]` means the role can be set on a proven adapter version.
      Add `--probe` to start each harness once, without a prompt, and confirm
      it offers that model.
    - `[advice]` never blocks. This one is about the reviewer: it is kept from
      editing by its ask-first mode, not by `write_policy: no-edits`, which
      needs Docker on an external harness
      ([Read-only roles run in Docker](roles.md#read-only-roles-run-in-docker)).
    - `garuda flow list` shows your flow with its roles:

    ```text title="What you should see"
    feature                  user      2 step(s)  roles: coder, reviewer
    ```

    A mistake is refused with the path of the bad value. For example, a
    reviewer step that asks for a `plan` no step produces:

    ```text title="What you should see"
    Error: config.invalid: flows.feature.steps[1].inputs[0]: /home/you/.agent/garuda.yaml: no earlier step outputs a plan (earlier steps output patch)
    ```

7.  **Run it**

    Run the flow in your checkout. This is the first command that uses your
    subscription.

    === "Linux"

        ```bash
        garuda flow run feature -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
        ```

        ```text title="What you should see"
        [garuda] build (attempt 1): done
        [garuda] review (attempt 1): done
        [garuda] review_approved after 1 round(s) (a review, not verification)
        [garuda] verification: passed (user-request)
        {"flow_session": "5d4e57e4-…", "state": "completed"}
        ```

    === "macOS"

        ```bash
        garuda flow run feature -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
        python -m pytest -q
        ```

        ```text title="What you should see"
        [garuda] build (attempt 1): done
        [garuda] review (attempt 1): done
        [garuda] review_approved after 1 round(s) (a review, not verification)
        [garuda] verification: unavailable
        {"flow_session": "5d4e57e4-…", "state": "completed"}
        ```

    The command exits `0` when the flow completed, `3` when it stopped,
    `2` when it refused to start, and `130` or `143` when it was interrupted
    by Ctrl-C or SIGTERM ([Run a flow](run-watch-resume.md#run-a-flow)). The
    coder's changes are in your working tree, ready to read with `git diff`
    and commit.

8.  **Watch it**

    `garuda flow run` stays in the foreground. From a second terminal:

    ```bash
    garuda flow show
    garuda flow show latest
    garuda web
    ```

    - `garuda flow show` lists this project's recent flows and their state.
    - `garuda flow show latest` prints the newest flow: each step attempt, the
      review, the checks and, while a step runs, a `live:` line.
    - `garuda web` starts the dashboard, where you open the same flow from **Activity**.

    If the flow stopped, the `stopped at step STEP: CODE` line says why, and
    `garuda flow resume latest` continues after the last finished step. See
    [Run, watch and resume](run-watch-resume.md) and [Recovery](recovery.md).

9.  **Change it: swap a model, add a step**

    The flow is yours to change. Two common edits:

    - **Swap a model.** Change one `model_id` line. Here the coder moves to
      `haiku` for small tasks. Keep the reviewer on a different model.
    - **Add a step.** Add a `planner` role and a `plan` step before the
      build, then pass the plan on with `inputs`.

    ```yaml title="garuda.yaml" hl_lines="3-7 10 24-27 30 35"
    version: 1
    roles:
      planner:
        harness: claude
        model_id: opus
        permissions: smart
        harness_mode: default
      coder:
        harness: claude
        model_id: haiku            # swapped from sonnet
        permissions: auto          # an unattended step must be able to edit
        approvals:
          allow: ["python -m pytest*"]   # tests the coder may run
      reviewer:
        harness: claude
        model_id: opus             # another model than the coder
        permissions: smart
        harness_mode: default      # asks before every change, so it cannot edit in a flow
    flows:
      feature:
        description: Plan, build one small feature, then review it.
        limits: {silence_min: 30}  # stop a step whose harness is silent for 30 minutes
        steps:
          - id: plan
            role: planner
            outputs: [plan]
            prompt: Keep the plan under 20 lines. Name the files to change and the tests to add.
          - id: build
            role: coder
            inputs: [plan]
            outputs: [patch]
            review: {by: reviewer, max_rounds: 2}
          - id: review
            role: reviewer
            inputs: [plan, patch]
            outputs: [review]
    ```

    `prompt` gives one step its own instructions on top of your task. Check
    the file again, then run it as before:

    ```bash
    garuda config check
    garuda flow list
    ```

    ```text title="What you should see"
    feature                  user      3 step(s)  roles: planner, coder, reviewer
    ```

</div>

## What you built

| Line in the file | What it gives you |
|---|---|
| `roles` | Who does each job: harness, exact model, the most it may do |
| `steps` with `inputs` and `outputs` | A fixed order of work, with a plan, a patch and a review handed on |
| `review: {by: reviewer, max_rounds: 2}` | An independent review, and at most two more build rounds |
| `limits: {silence_min: 30}` | A stop for a harness that hangs |
| `--check` or `checks:` | Your own command decides whether the result is verified |

## Good to know

!!! note "Changing a flow changes its digest"
    Edit the file between flows, not while one is stopped. A checked flow
    refuses to resume after its definition changed.

!!! warning "An allowed test command runs code the agent wrote"
    Keep `approvals.allow` patterns narrow. For long unattended flows, add
    `isolation: worktree` to the flow so it works in its own Git worktree
    ([Isolation](defining-flows.md#isolation-shared-or-worktree)).

??? question "Can a step use Garuda's own native harness?"
    Yes. Give a role `harness: native`. Its `model_id` is a provider model
    string or the name of a model alias from `~/.agent/settings.yaml`. That
    role calls the model directly, so it needs a provider API key or a local
    model; the other roles keep their own logins. See
    [Models: in a workflow](../harness/models.md#in-a-workflow) and
    [Use the native harness as a role](../guides/external-harnesses.md#use-the-native-harness-as-a-role).

??? question "Can the flow loop until the tests pass?"
    Yes, with a check step and `on_result`, both off by default. See
    [Check steps](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail).

??? question "Can two reviewers run at the same time?"
    Yes, as a parallel group of read-only reviewers. See
    [Parallel groups](defining-flows.md#parallel-groups).

## Where to go from here

<div class="grid cards" markdown>

-   :material-file-tree: **Defining a flow**

    ---

    Every step key: parallel groups, sign-off steps, retries, branching and
    worktrees.

    [:octicons-arrow-right-24: Flow reference](defining-flows.md)

-   :material-message-text: **Prompting**

    ---

    What each step is told, and how to write good step instructions.

    [:octicons-arrow-right-24: Prompting](prompting.md)

-   :material-check-decagram: **Checked flows**

    ---

    Check entries, time limits and what a checked flow guarantees.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-account-network: **Build a dynamic workflow**

    ---

    List the agents and let a lead split the work between them.

    [:octicons-arrow-right-24: Tutorial](../use-cases/dynamic-workflow.md)

-   :material-view-gallery: **Examples gallery**

    ---

    Runnable projects for common workflow shapes.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>
