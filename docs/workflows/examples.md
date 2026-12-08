# Examples

The repository's
[`examples/`](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)
folder holds runnable workflow projects. Each folder has a `garuda.yaml` to
copy, the exact commands, and the output to expect. All of them run on
Claude Code logins and need no API key.

Pick the one closest to what you want, run it as is, then change it.

## How to run any example

Every example uses your **user** file, `~/.agent/garuda.yaml`, and the
practice repository that `garuda starter example` creates:

```bash
mkdir -p ~/.agent
cp -n examples/review-loop/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

`cp -n` never overwrites an existing file. If you already have one, merge the
example's `roles` and `flows` into it. `config check --probe` should print
`[ok]` for every role; `role.model_unavailable` means your plan does not offer
that model id, so pick another. The task used throughout is:

```bash
garuda flow run reviewed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
garuda flow show latest
```

## At a glance

| Example | Shape | Needs |
|---|---|---|
| [single-agent-claude](#single-agent-claude) | One role, no flow | Claude Code |
| [plan-build-review](#plan-build-review) | Plan → build → review, checked | Claude Code; Linux for `--check` |
| [review-loop](#review-loop) | Build ⇄ review rounds | Claude Code |
| [parallel-review](#parallel-review) | Build, two reviewers at once, merge | Claude Code, Docker and an image |
| [mixed-harnesses](#mixed-harnesses) | A different harness per step | Claude Code and OpenCode (or Codex) |
| [long-run-worktree](#long-run-worktree) | One step for hours in its own worktree | Claude Code; Docker to merge |
| [dashboard-flow](#dashboard-flow) | Start and drive a flow from the browser | Claude Code; Linux to start flows |
| [research-flow](#research-flow) | A lead delegates web research to parallel subagents, then citations | Claude Code with web search and fetch |

## single-agent-claude

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/single-agent-claude).
One role, `coder`, on Claude Code with `haiku`, set as `defaults.role`. It is
the smallest useful `garuda.yaml` and shows a [role](roles.md) on its own:

```bash
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
garuda sessions show latest
```

## plan-build-review

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/plan-build-review).
Fable plans, Opus builds, Fable reviews; one extra review round; your tests
decide verification. The planner and reviewer cannot edit because their
harness mode asks before every change and a flow step answers nothing.
[Your first flow](first-flow.md) walks through it line by line.

```bash
garuda flow run plan-build-review-local -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
```

## review-loop

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/review-loop).
The smallest [review loop](defining-flows.md#review-loops): a Sonnet coder and
an independent Opus reviewer with `max_rounds: 2`, so up to three build
rounds. If the last round still requests changes, the flow stops with
`flow.review_changes_requested` (exit 3).

```bash
garuda flow run reviewed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

## parallel-review

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/parallel-review).
A coder builds; `security` (Opus) and `tests` (Sonnet) review the result at
the same time as a [parallel group](defining-flows.md#parallel-groups); a lead
merges both sets of findings. External parallel members must be
`permissions: readonly`, so it needs Docker and an image with
`claude-agent-acp` installed and logged in, named in
`harnesses.claude.confinement.image`. Run it without `--check`: a checked flow
refuses parallel groups.

```bash
garuda flow run fan-out-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

To read one member only, a later step can ask for
`inputs: [{type: findings, from: "audit:security"}]`.

## mixed-harnesses

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/mixed-harnesses).
Claude Code plans (Sonnet) and reviews (Opus); OpenCode builds with the model
from its own configuration, so its role has no `model_id` and needs
`permissions: auto`. A comment shows the same coder on Codex. A Claude
reviewer of an OpenCode coder is always independent.

```bash
garuda runtime inspect opencode
garuda flow run mixed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
```

## long-run-worktree

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/long-run-worktree).
One coder step with [`long_run`](long-running-steps.md#long-steps-the-turn-loop)
(fresh session every 15 turns or 2 hours, pause after 3 turns without
progress) and [`limits`](long-running-steps.md#step-limits), in its own
[worktree](long-running-steps.md#worktree-isolation-and-checkpoints). Merge
the result with a checked, Docker-run merge:

```bash
garuda flow run overnight -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests for every transition"
garuda sessions merge FLOW_ID --check "python -m pytest -q -p no:cacheprovider" --image my-checks
garuda sessions remove-worktree FLOW_ID
```

The default check image has no pytest, so the README builds `my-checks` first.

## dashboard-flow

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

## research-flow

[Folder](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/research-flow).
Roles for the packaged [`research` flow](research-flows.md): an Opus `lead`,
Sonnet `researcher` and `citer`, all `permissions: smart`, the citer in
`harness_mode: default`, and `harnesses.claude.max_parallel: 4` so a round's
four workers run together. It defines no flow of its own. It does not use the
practice repository: run it in any small Git directory, from a terminal and
without `--check`.

```bash
garuda flow run research -t "How do the EU AI Act's obligations for general-purpose AI models differ from the US approach as of 2026?"
```

A research run starts many sessions and costs many times a single run; see
[Cost](research-flows.md#cost).

## With the native harness

None of the examples needs an API key. To try a step on Garuda's own loop,
change that role to `harness: native` with a provider `model_id` and set the
provider's key; drop `harness_mode` and `approvals`, which apply to external
harnesses only, and do not use it for the `long_run` step. See
[The Garuda harness](../harness/index.md).

## Limits and gotchas

- The examples were run end to end on Garuda's fake harness in its test suite;
  the outputs in the READMEs come from those runs or from real runs where
  stated. Model names depend on your plan.
- A configured `checks:` key in your `garuda.yaml` makes every flow checked,
  which breaks `parallel-review` and `research-flow`.

## See also

- [Your first flow](first-flow.md) and [Defining a flow](defining-flows.md).
- [Worked example: Codex and Claude](../use-cases/codex-and-claude.md).
- [Python SDK examples](../sdk/examples.md).
- [CLI reference](../reference/cli.md#garuda-flow-run).
