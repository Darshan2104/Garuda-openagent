# Your first flow

Run a ready-made plan → build → review flow on your own subscription in four steps.

A **flow** is a fixed series of steps, each done by a **role**: a harness and
an exact model with the permissions you choose. In this flow one model plans,
a second builds, and a different model reviews the result.

```mermaid
flowchart LR
  plan["plan<br/>planner"] -- "plan" --> build["build<br/>coder"]
  build -- "patch" --> review["review<br/>reviewer"]
  review -- "changes requested<br/>(max_rounds)" --> build
  review -- "approved" --> checks{"--check<br/>your tests"}
```

## Before you start

- [Install and first run](../guides/getting-started.md) done: Garuda
  installed, and Claude Code or Codex installed and logged in.
  [Use your subscriptions](subscriptions.md) has the commands.
- A Git checkout with at least one commit. The steps use a small practice
  repository.
- Python with pytest, so that `python -m pytest -q` works in the project.
  Stock macOS has no `python` command: use the project's virtual environment
  or adjust the command.
- Linux if you want `--check` on a flow. On macOS, leave `--check` out.
- About 10 minutes plus the agents' time.

## Run it

<div class="gd-steps" markdown>

1.  **Set up the roles**

    === "Claude Code"

        `garuda init` writes the roles and a copy of the flow that needs no
        Docker. The two `--model` options give the coder Sonnet and the
        reviewer Opus, so the review is independent.

        ```bash
        garuda init --flows plan-build-review --model claude=sonnet --model claude=opus
        ```

        ```text title="What you should see"
        [garuda] proposed /home/you/.agent/garuda.yaml:
          harnesses found: claude
          flows: plan-build-review
          role scout: claude, model sonnet
          role planner: claude, model sonnet
          role coder: claude, model sonnet
          role reviewer: claude, model opus
          independent review: reviewer runs as claude · opus; coder as claude · sonnet
          flow plan-build-review: at most 7 invocations (planner ×1, coder ×3, reviewer ×3); cost unknown
        ```

        It then prints the file and asks before it writes
        `~/.agent/garuda.yaml`. An existing file is backed up first.

    === "Codex"

        Save this file as `~/.agent/garuda.yaml`. It defines three roles on
        Codex and its own copy of the flow that needs no Docker.

        ```yaml title="garuda.yaml"
        version: 1
        roles:
          planner:
            harness: codex
            model_id: gpt-5.6-sol
            permissions: smart
            harness_mode: read-only    # asks before every edit, so it cannot edit in a flow
          coder:
            harness: codex
            model_id: gpt-6.2-sol
            permissions: auto          # an unattended step must be able to edit
            approvals:
              allow: ["python -m pytest*"]   # commands the coder may run without you
          reviewer:
            harness: codex
            model_id: gpt-5.6-sol      # differs from the coder, so the review is independent
            permissions: smart
            harness_mode: read-only
        flows:
          plan-build-review:           # replaces the packaged flow of this name
            description: Plan, build and review in your checkout, without Docker.
            limits: {silence_min: 30}  # stop a step whose harness is silent for 30 minutes
            steps:
              - {id: plan, role: planner, outputs: [plan]}
              - id: build
                role: coder
                inputs: [plan]
                outputs: [patch]
                review: {by: reviewer, max_rounds: 2}
              - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
        ```

        `garuda init` on a machine with only Codex proposes read-only roles
        that need a Docker image, which is why this tab writes the file by
        hand. With this file, `garuda config check` prints one `[advice]`
        line about the review step (`advice.edit_unchecked`). That is
        expected: the reviewer is kept from editing by its ask-first mode,
        and advice never blocks a run.

2.  **Check before you run**

    ```bash
    garuda doctor
    garuda config check --probe
    garuda flow list
    ```

    `garuda doctor` checks that each harness your roles use is installed and
    logged in. `config check --probe` starts each harness once, without a
    prompt, and confirms the model and mode each role asks for. With the
    Claude Code setup the lines look like this:

    ```text title="What you should see"
    [ok] coder: claude sonnet — claude 0.110.1 offers mode=acceptEdits, model=sonnet
    [ok] planner: claude sonnet — claude 0.110.1 offers mode=default, model=sonnet
    [ok] reviewer: claude opus — claude 0.110.1 offers mode=default, model=opus
    [ok] scout: claude sonnet — claude 0.110.1 offers mode=default, model=sonnet
    ```

    `flow list` shows every flow you can run and any role it needs that you
    have not defined (`undefined roles: second-reviewer, lead`).

3.  **Run the flow**

    Make the practice repository (or `cd` to a project of your own), then
    start the flow with a task:

    ```bash
    garuda starter example reconnect ~/garuda-reconnect
    cd ~/garuda-reconnect
    garuda flow run plan-build-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
    ```

    ```text title="What you should see"
    [garuda] plan (attempt 1): done
    [garuda] build (attempt 1): done
    [garuda] review (attempt 1): done
    [garuda] review_approved after 1 round(s) (a review, not verification)
    [garuda] verification: unavailable
    {"flow_session": "5d4e57e4-…", "state": "completed"}
    ```

    `flow run` prints one line per step attempt, the review result and the
    verification, then one JSON line with the flow's ID. It exits `0` when
    the flow completed, `3` when it stopped, `2` when it refused to start
    (an unknown flow, a missing role, an invalid `garuda.yaml`), and `130`
    or `143` when it was interrupted by Ctrl-C or SIGTERM
    ([Run a flow](run-watch-resume.md#run-a-flow)).

    !!! tip "Let your tests decide (Linux)"
        Add `--check "python -m pytest -q"` to the command. `--check`
        (repeatable) names the acceptance checks that decide whether the
        result is **verified**, and the line reads
        `verification: passed (user-request)`. A flow with checks is a
        *checked flow*: Garuda runs each step in its own supervised worker,
        so an interrupted step can be resumed safely. Checked flows need
        Linux; on macOS run your tests yourself. An approved review is not
        verification: only your checks verify.

4.  **Read the results**

    ```bash
    garuda flow show latest
    git diff
    ```

    ```text title="What you should see"
    flow plan-build-review: completed
      review of build: approved; packet coverage: complete
      plan (attempt 1): done; outputs: plan; claude/sonnet; 41.0s
        prompt ~72 tok (288 chars); sessions 1, turns 1, tool calls 4; ...
      build (attempt 1): done; outputs: patch; claude/sonnet; 192.0s
      ...
    ```

    The coder's changes are in your working tree, ready to review and commit.

</div>

## What the file says

Print the flow you just ran with `garuda config show --flow plan-build-review`.
Each part does one job:

- **`harness` and `model_id`** pick who does the work. Any step can use any
  harness: Claude Code, Codex and others, or the native harness.
- **`permissions`** is a ceiling. `auto` lets the harness decide what to ask;
  in a flow step nobody answers, so a request it does ask is denied.
  `approvals.allow` lists shell commands a step may run anyway.
- **No `permissions` line** (the coder `garuda init` writes) means the role
  may do at most `smart`: it edits files, and anything else it asks for, such
  as running your tests, is denied in a flow. To let the coder run tests
  itself, give it `permissions: auto` and an `approvals.allow` list
  ([Commands a flow step may run without you](roles.md#commands-a-flow-step-may-run-without-you)).
- **`harness_mode`** picks the harness's own permission mode. `default`
  (Claude Code) and `read-only` (Codex) ask before every change, so a planner
  or reviewer cannot edit inside a flow.
- **`outputs` and `inputs`** pass typed artifacts between steps: the planner's
  `plan` reaches the coder and the reviewer.
- **`review`** on the build step makes the last step its reviewer. With
  `max_rounds: 2`, a review that requests changes sends the findings back to
  the coder at most twice. The reviewer must differ from the coder in harness
  or model (`flow.review_not_independent` otherwise).

!!! note "The packaged flow and your copy"
    Garuda ships a flow called `plan-build-review` whose planner and reviewer
    steps are `write_policy: no-edits`. On an external harness that needs a
    Docker confinement image. Without one, `garuda init` copies the flow into
    your file without `no-edits`, and the read-only roles are kept from
    editing by their ask-first mode instead. A flow with the same name in your
    file replaces the packaged one.

Roles are explained in [Roles](roles.md) and flows in
[Defining a flow](defining-flows.md). Every key of
[`roles`](../reference/configuration.md#roles) and
[`flows`](../reference/configuration.md#flows) is in the
[Configuration reference](../reference/configuration.md).

## More ways to read a flow

```bash
garuda flow show latest
garuda sessions --limit 5
garuda sessions show latest
garuda flow export latest --out trace.jsonl
```

- `flow show` prints the flow's state, the verification and each check, the
  review, one line per step attempt (status, outputs, harness and model,
  duration) and a measure line under each: prompt size, turns, tool calls and
  reported usage. A stopped flow shows the step, the code and the message. Add
  `--json` for everything. With checks, it adds lines such as
  `check 1: passed, host, exit 0, 5.4s: python -m pytest -q`.
- `garuda sessions` lists the flow and one session per step attempt;
  `sessions show ID` prints a step's full record.
- `flow export` writes the whole trajectory as JSON lines.

`garuda web` shows the same flow in the dashboard: open it from **Activity**. Its
**Picture** tab shows each step's live status; see [Web dashboard](../guides/web-dashboard.md).

## When a flow stops

Run `garuda flow show latest` first: its `stopped at step STEP: CODE` line
says what happened. The common cases:

| What happened | What to do |
|---|---|
| A step failed or gave no usable output | `garuda flow resume latest` reruns that step; finished steps are kept |
| A Claude step hit its usage limit (`flow.quota_wait`) | A checked flow waits for the reset and continues by itself. Otherwise run `garuda flow resume latest` after the reset, or turn on `garuda recovery enable` before you start flows so Garuda continues them for you |
| You pressed Ctrl-C | The flow usually stops with `flow.interrupted`, and `garuda flow resume latest` runs the step again. If Garuda cannot prove the step's processes are gone, a flow without checks stops with `flow.quarantined` instead: inspect the workspace and start a new flow |
| The reviewer still wants changes after the last round (`flow.review_changes_requested`) | Start a new flow, perhaps with a higher `max_rounds` |

The full table, including crashes and dashboard-started flows, is in
[Recovery](recovery.md#what-to-do-when-a-flow-stops).

## More examples to run

Each of these is a folder under
[`examples/`](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)
with a `garuda.yaml`, the exact commands and the output to expect:

| Example | Shows |
|---|---|
| `single-agent-claude` | One role on Claude Code, no API key |
| `plan-build-review` | A plan → build → review flow with Fable planning and reviewing and Opus coding |
| `review-loop` | A coder and an independent reviewer with `max_rounds` |
| `parallel-review` | A parallel group of read-only reviewers whose findings are merged |
| `long-run-worktree` | A long step with `long_run` and `limits`, in its own Git worktree |
| `mixed-harnesses` | Claude Code plans and reviews, OpenCode (or Codex) builds |
| `python-sdk` | Driving a harness from Python |
| `dashboard-flow` | Starting and following a flow from `garuda web` |

## Next steps

<div class="grid cards" markdown>

-   :material-hammer-wrench: **Build your own workflow**

    ---

    Write your own roles and steps, one small change at a time.

    [:octicons-arrow-right-24: Build one](build-your-own.md)

-   :material-account-key: **Use your subscriptions**

    ---

    Connect Codex, OpenCode and others, and mix them in one flow.

    [:octicons-arrow-right-24: Connect them](subscriptions.md)

-   :material-check-decagram: **Checked flows**

    ---

    Make your tests decide whether the result is verified.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-play-circle: **Run, watch and resume**

    ---

    Follow a running flow, resume a stopped one and recover from limits.

    [:octicons-arrow-right-24: Run a flow](run-watch-resume.md)

</div>

Also useful: [Roles](roles.md) for harness modes and approvals,
[Prompting](prompting.md) for step instructions,
[Long-running steps](long-running-steps.md) for steps that run for hours,
[Recovery](recovery.md), [Configuration](configuration.md) and the
[Examples gallery](examples.md).
