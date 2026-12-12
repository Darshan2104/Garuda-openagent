# Workflows

A **workflow** in Garuda is a set of **roles** and a **flow** that uses them.
A role names a harness, an exact model and the permissions for one job. A flow
is a fixed list of steps; each step is done by a role, and the steps hand typed
results (a plan, a patch, a review) to each other. Garuda runs every step as
its own session, records what happened, and can check the result with your
tests.

Use a workflow when one agent is not enough: when you want one model to plan,
another to code, and a third to review, or when a step must work for hours
unattended and pick up where it left off after an interruption.

## What you need

- **Garuda installed** and a Git checkout with at least one commit to work in.
  See [Install and first run](../guides/getting-started.md).
- **At least one harness installed and logged in with its own CLI**: Claude
  Code, Codex, OpenCode or oh-my-pi. Garuda launches the harness over ACP and
  never reads or stores your vendor login. See
  [Connecting harnesses over ACP](../guides/external-harnesses.md).
- **No API key**, unless a role uses `harness: native` (Garuda's own agent
  loop), which calls a model provider directly and needs that provider's key.
- **Linux** if you want *checked* flows (`--check`). On macOS a flow runs
  without checks, and you run your tests yourself.
- **Docker and an image you built** only for read-only roles on an external
  harness (see [Read-only roles run in Docker](roles.md#read-only-roles-run-in-docker)).

## A five-minute first flow

Write two roles and one flow in your user file, `~/.agent/garuda.yaml`. This
example runs both roles on Claude Code with different models, so the review is
independent:

```yaml
# ~/.agent/garuda.yaml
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

`flow run` prints one line per step attempt, the review result, the
verification and a closing JSON line:

```text
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

`verification: unavailable` means no check ran. On Linux, add
`--check "python -m pytest -q"` to let your tests decide whether the result
counts as verified. [Your first flow](first-flow.md) walks through a longer
plan → build → review example line by line.

## Pages in this section

| Page | Read it to |
|---|---|
| [Your first flow](first-flow.md) | Set up a plan → build → review team and run it end to end |
| [Roles](roles.md) | Define roles: harness, model, effort, mode, agent, fallbacks, allowed commands |
| [Connecting harnesses over ACP](../guides/external-harnesses.md) | Install and log in to Claude Code, Codex, OpenCode and others, and use them as roles |
| [Defining a flow](defining-flows.md) | Write steps, inputs and outputs, review loops, parallel groups, retries and isolation |
| [Prompting](prompting.md) | Give a step its own instructions and see exactly what each step is told |
| [Configuration](configuration.md) | Look up every workflow key in `garuda.yaml` in one place |
| [Checked flows](checked-flows.md) | Make your tests decide whether a flow's result is verified |
| [Long-running steps](long-running-steps.md) | Let one step work for hours with deadlines, watchdogs, fresh sessions and checkpoints |
| [Run, watch and resume](run-watch-resume.md) | Start a flow, follow it, read its record, answer approvals and resume it |
| [Recovery](recovery.md) | Know what to do after an interruption, a crash or a usage limit |
| [Publish and follow a pull request](publish-and-follow.md) | Push an approved worktree flow and send failing CI and review comments back to a reviewed round |
| [Research flows](research-flows.md) | Answer a question from the web with a lead that delegates to parallel subagents, then cite the sources |
| [Starters and ready-made workflows](starters.md) | Run packaged flows and starters without writing a flow |
| [Examples](examples.md) | Copy a runnable example for a common workflow shape |

To see how workflows relate to Garuda's own agent loop, read
[Harness and workflows together](../guides/harness-and-workflows.md).

## With the native harness

Any role can use `harness: native`, so a step runs on Garuda's own agent loop
instead of an external harness. That needs a provider API key and an exact
provider model string as `model_id`, and it brings the native loop's tools,
permission rules, skills and MCP servers to that step. Native and external
steps mix freely in one flow. See [The Garuda harness](../harness/index.md) and
[Use the native harness as a role](../guides/external-harnesses.md#use-the-native-harness-as-a-role).

## Limits and gotchas

- A flow is sequential. A parallel group runs read-only reviewers side by
  side, and a delegate step runs web-research workers side by side. The only
  parallel editing inside one flow is a delegate step with `mode: edit`, off
  by default ([Parallel editing](defining-flows.md#parallel-editing)). To have
  several agents edit the same files, run separate sessions in their own
  worktrees (`garuda run --bg --isolation worktree`).
- A review is not verification. Only checks you choose make a result
  verified; see [Checked flows](checked-flows.md).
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
