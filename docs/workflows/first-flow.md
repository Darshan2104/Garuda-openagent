# Your first flow

A **flow** is a fixed series of steps, each done by a **role**: a harness and
an exact model with the permissions you choose. This page takes you from one
agent to a plan → build → review team: Fable plans and reviews, Opus codes,
and your tests decide whether the result counts as verified. It is for anyone
who has run a single task and wants to set up a multi-agent workflow.

<p class="gd-facts">Before you start: [Install and first run](../guides/getting-started.md) done with
Claude Code · Linux for `--check` on a flow · about 10 minutes plus the
agents' time</p>

```mermaid
flowchart LR
  plan["plan<br/>planner · fable"] --> build["build<br/>coder · opus"]
  build --> review["review<br/>reviewer · fable"]
  review -- "changes requested<br/>(max_rounds)" --> build
  review --> checks{"--check<br/>your tests"}
```

## 1. Define the roles and the flow

Roles and flows live in your user file, `~/.agent/garuda.yaml`. Copy the
[plan-build-review example](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/plan-build-review)
from the repository, or merge it into the file you already have:

```bash
cp -n examples/plan-build-review/garuda.yaml ~/.agent/garuda.yaml
```

```yaml
# ~/.agent/garuda.yaml
version: 1
roles:
  planner:
    harness: claude
    model_id: fable
    effort: high
    permissions: smart
    harness_mode: default    # Claude Code asks before every change; a flow step
                             # has no one to answer, so the planner cannot edit
  coder:
    harness: claude
    model_id: opus
    effort: high
    permissions: auto        # an unattended flow step must be able to edit
    approvals:
      allow: ["python -m pytest*"]   # commands the coder may run without you
  reviewer:
    harness: claude
    model_id: fable          # differs from the coder, so the review is independent
    effort: high
    permissions: smart
    harness_mode: default
flows:
  plan-build-review-local:
    description: Plan, build and review in your checkout, without Docker.
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

What each part does:

- **`harness` and `model_id`** pick who does the work. Any step can use any
  harness: Claude Code, Codex, OpenCode or Garuda's native loop.
- **`permissions`** is a ceiling. `auto` lets Claude Code decide what to ask;
  in a flow step nobody answers, so a request it does ask is denied.
  `approvals.allow` lists shell commands a step may run anyway.
- **`outputs` and `inputs`** pass typed artifacts between steps: the planner's
  `plan` reaches the coder and the reviewer.
- **`review`** on the build step makes the last step its reviewer. With
  `max_rounds: 1`, a review that requests changes sends the findings back to
  the coder once more. The reviewer must differ from the coder in harness or
  model (`flow.review_not_independent` otherwise).

Garuda also ships a flow called `plan-build-review` that uses the same roles,
with the planner and reviewer as `write_policy: no-edits`. On an external
harness that needs a Docker confinement image, which is why this example
defines its own flow. Print any flow with `garuda config show --flow NAME`.
Roles are explained in [Roles](roles.md) and flows in [Defining a flow](defining-flows.md),
and every key of [`roles`](../reference/configuration.md#roles) and [`flows`](../reference/configuration.md#flows) is in the
[Configuration reference](../reference/configuration.md).

## 2. Check before you run

```bash
garuda config check --probe
garuda flow list
```

`config check --probe` starts each harness once, without a prompt, and
confirms the model, effort and mode each role asks for:

```text
[ok] coder: claude opus — claude 0.110.1 offers effort=high, mode=auto, model=opus
[ok] planner: claude fable — claude 0.110.1 offers effort=high, mode=default, model=fable
[ok] reviewer: claude fable — claude 0.110.1 offers effort=high, mode=default, model=fable
```

`flow list` shows every flow you can run and any role it needs that you have
not defined (`undefined roles: scout`).

## 3. Run the flow

A flow runs in a Git checkout with at least one commit. Use the practice
repository from [Install and first run](../guides/getting-started.md#4-run-a-first-task), or your own:

```bash
cd ~/garuda-reconnect
garuda flow run plan-build-review-local -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
```

`--check` (repeatable) names the acceptance checks that decide whether the
result is **verified**. A flow with checks is a *checked flow*: on Linux,
Garuda runs each step in its own supervised worker, so an interrupted step can
be resumed safely. Checked flows need Linux; on macOS run the flow without
`--check` and run your tests yourself.

`flow run` prints one line per step attempt, the review result and the
verification, then one JSON line with the flow's ID:

```text
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: passed (user-request)
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

It exits `0` when the flow completed, `3` when it stopped, and `2` when it
refused to start (an unknown flow, a missing role, an invalid `garuda.yaml`).
An approved review is not verification: only your checks verify.

## 4. Read the results

```bash
garuda flow show latest
garuda sessions --limit 5
garuda sessions show latest
garuda flow export latest --out trace.jsonl
git diff
```

```text
flow plan-build-review-local: completed
  verification: passed (user-request)
    check 1: passed, host, exit 0, 5.4s: python -m pytest -q
  review of build: approved; packet coverage: complete
  plan (attempt 1): done; outputs: plan; claude/fable; 41.0s
    prompt ~72 tok (288 chars); sessions 1, turns 1, tool calls 4; ...
  build (attempt 1): done; outputs: patch; claude/opus; 192.0s
  ...
```

- `flow show` prints the flow's state, the verification and each check, the
  review, one line per step attempt
  (status, outputs, harness and model, duration) and a measure line under
  each: prompt size, turns, tool calls and reported usage. A stopped flow
  shows the step, the code and the message. Add `--json` for everything.
- `garuda sessions` lists the flow and one session per step attempt;
  `sessions show ID` prints a step's full record.
- `flow export` writes the whole trajectory as JSON lines.
- The coder's changes are in your working tree, ready to review and commit.

`garuda web` shows the same flow on the dashboard's Flows and Sessions pages,
with each step's live status; see [Web dashboard](../guides/web-dashboard.md).

## 5. When a flow stops

Run `garuda flow show latest` first: its `stopped at step STEP: CODE` line
says what happened. The common cases:

| What happened | What to do |
|---|---|
| A step failed or gave no usable output | `garuda flow resume latest` reruns that step; finished steps are kept |
| A Claude step hit its usage limit (`flow.quota_wait`) | A checked flow waits for the reset and continues by itself. Otherwise run `garuda flow resume latest` after the reset, or turn on `garuda recovery enable` before you start flows so Garuda continues them for you |
| You pressed Ctrl-C | A checked flow: `garuda flow resume latest`. A flow without checks cannot resume a step that was interrupted mid-way (`flow.quarantined`); start a new flow |
| The reviewer still wants changes after the last round (`flow.review_changes_requested`) | Start a new flow, perhaps with a higher `max_rounds` |

The full table, including crashes and dashboard-started flows, is in
[Recovery](recovery.md#what-to-do-when-a-flow-stops).

## Next steps

Each of these is a folder under
[`examples/`](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)
with a `garuda.yaml`, the exact commands and the output to expect:

| Example | Shows |
|---|---|
| `single-agent-claude` | One role on Claude Code, no API key |
| `plan-build-review` | This page's flow |
| `review-loop` | A coder and an independent reviewer with `max_rounds` |
| `parallel-review` | A parallel group of read-only reviewers whose findings are merged |
| `long-run-worktree` | A long step with `long_run` and `limits`, in its own Git worktree |
| `mixed-harnesses` | Claude Code plans and reviews, OpenCode (or Codex) builds |
| `python-sdk` | Driving a harness from Python |
| `dashboard-flow` | Starting and following a flow from `garuda web` |

- To learn the flow model in depth, read [Defining a flow](defining-flows.md)
  and [Prompting](prompting.md).
- To tune roles, harness modes and approvals, see [Roles](roles.md).
- To make your tests decide, see [Checked flows](checked-flows.md); for steps
  that run for hours, [Long-running steps](long-running-steps.md).
- To follow, resume and recover a flow, see
  [Run, watch and resume](run-watch-resume.md) and [Recovery](recovery.md).
- Every workflow key is in [Configuration](configuration.md); more runnable
  projects are in [Examples](examples.md).
- To pick and set up other harnesses (Codex, OpenCode), see
  [External harnesses](../guides/external-harnesses.md).
