# Subagents and editing workers

Let the agent hand part of a task to a child agent and get back only a short result.

With the `invoke_subagent` tool, the agent can start another agent (`explore`,
`plan`, `reviewer`, `investigate` or your own) on a subtask. The child works in
its own context and returns a short result, so its reading and dead ends don't
fill the parent's conversation.

```mermaid
flowchart LR
  parent["Parent agent<br/>(your run)"] -->|"invoke_subagent:<br/>profile, task, handoff"| child["Child agent<br/>(its own context)"]
  child -->|"works in the<br/>same workspace"| work["Workspace"]
  child -->|"short result"| parent
```

## When to use it

- A question needs a lot of reading, but the main run only needs the answer.
- You want an independent read-only review before the agent finishes.
- You want a cheaper model to gather evidence while the main model stays in
  control ([collection](#a-cheaper-model-for-investigation)).

## Quick example

```bash
garuda run -t "Use the investigate subagent to find where the retry budget is configured, then raise it to 5"
```

The packaged `build` agent can start any agent by name; asking for one in
the task is usually enough.

## How to use it

### `invoke_subagent`

The model calls it with:

| Argument | Meaning |
|---|---|
| `profile` | The agent to start |
| `task` | The subtask, in words |
| `handoff` | What the child starts with: `brief` (default; a compact card with the goal, changed files, checks run and buffer ids), `none` (cold start) or `full` (the whole conversation; expensive) |

The child's result comes back as the tool result: a readable summary, plus a
validated JSON value when the child has an
[output schema](agent-definitions.md#structured-output). The child's full
trace is saved under the parent session's `subagents/` folder.

### Which children an agent may start

```yaml title=".agent/agents/coordinator.yaml"
version: 1
extends: garuda/build
tools:
  subagents: [explore, reviewer, api-summary]
```

`tools.subagents` is enforced when a child starts, and a child can only
narrow it further. `[]` turns delegation off. A version 1 agent that does not
set it may start `explore`, `plan` and `reviewer` only; the packaged
(older-format) `build` agent sets no list and may start any agent.

### Bounds

A run's whole tree is limited to two levels deep and eight launches, one child
at a time, and a child never runs past the parent's remaining turns or
deadline. `--max-run-tokens` and `--max-run-cost-usd` budgets are shared by the
whole tree ([Budgets](budgets-and-checks.md#cap-tokens-and-cost)).

A child never has more authority than its parent. Each of its calls must pass
both its own permission rules and the parent's (including
`--permission-mode` and any dashboard ceiling); the stricter wins, and an
approval is asked once, through the parent. A child uses only tools the parent
already has and never opens its own MCP connections.

### The investigate subagent

`garuda/investigate` is a read-only child that must return a report matching a
fixed schema: the question, conclusions that each cite their evidence, the
sources it read or ran, hypotheses it ruled out and why, and what it did and
did not examine. A report that doesn't match is sent back for repair. The
parent receives only the validated report. Confidence values are the
investigator's own claim, not a measured probability.

### Typed results from a child

A child whose agent has `output.schema` returns its accepted JSON through the
ordinary tool result, with the schema and producer identity. Up to 8 KiB
arrives inline; larger values are stored in the parent's output buffer and
read with `buffer_slice`. If the parent lacks `buffer_slice`, a large value is
reported as unavailable rather than clipped. A failed child, or one whose
output failed validation, supplies no value. Details:
[Delegate a typed result](../use-cases/customize.md#delegate-a-typed-result).

### A cheaper model for investigation

**Collection** gives the main (reasoning) model a second, cheaper model for
bounded read-only jobs. It is off by default and configured in your global
settings:

```yaml title="~/.agent/settings.yaml"
models:
  strong:
    model: openrouter/VENDOR/REASONING_MODEL
  fast-reader:
    model: openrouter/VENDOR/FAST_MODEL
model_bindings:
  default:
    reasoning: strong
    collection: fast-reader
model_bindings_default: default
collection:
  enabled: true
  profile: explore
  handoff: brief            # brief or none; full is rejected
  budget:
    max_jobs_per_run: 8
    max_parallel_jobs: 3
    max_turns_per_job: 12
    max_tokens_per_job: 30000
```

- The reasoning model stays in control and must call `delegate_collection`.
  A collection job cannot edit the workspace or finish the task; it returns a
  bounded JSON report.
- A `brief` handoff contains the working-state card and buffer pointers, not
  the parent transcript. A job may be narrowed to workspace paths and web URL
  prefixes; evidence outside them is rejected.
- If a job ends after gathering evidence without submitting, Garuda makes one
  last attempt with only `submit_collection` available.
- `enabled` must be a YAML `true` or `false`. A quoted `"false"` or `"no"`
  or a number is refused rather than read as on; quoted budget numbers are
  refused too, with an error naming the file and field.
- Other budget keys: `max_total_tokens_per_run`, `max_cost_usd_per_run`,
  `deadline_fraction` (share of the parent's deadline, default 0.5).
- A profile or project `collection:` block can restate `enabled`, `profile`
  and `handoff`, but budgets may only narrow your global ceiling. A budget
  key set to `null` there counts as not set and inherits your global value, so
  it cannot remove a ceiling you set globally.
- `--collection-model MODEL` or `GARUDA_COLLECTION_MODEL` picks the model for
  one run; `--no-collection` removes the role and its tool entirely.
- MCP tools are unavailable to collection jobs unless your global
  `~/.agent/mcp.json` declares a tool `read_only` with `tool_effects`.

The non-mutating toolkit is a guardrail; use a read-only mount when strict
write confinement matters.

### Editing workers (Python API)

An editing worker is a native child that edits a detached Git snapshot of the
repository instead of your workspace. Its patch is applied to the parent only
through a separate, checked integration step, after checks pass in Docker
against the exact candidate. This is an opt-in Python API
(`LocalEditingWorkers`, `AgentConfig(editing_workers=...)`); with it, the
model gets `editing_worker: true` on `invoke_subagent`, an
`integrate_editing_worker` tool, and optionally `fan_out_editing_workers` for
a bounded batch. Workers need a local workspace and a child agent with an
output schema. Two commands manage leftovers:

```bash
garuda sessions cleanup-workers SESSION
garuda sessions discard-worker SESSION CANDIDATE_ID
```

The full guide is in
[Isolate a native editing worker](../use-cases/teams.md#isolate-a-native-editing-worker).

## Examples

### Get a read-only review before the run finishes

Use this when you want a second look at a change from an agent that cannot
edit. The `reviewer` agent is read-only; its findings come back to the parent,
which fixes them before it finishes.

```bash
garuda run -t "Fix the off-by-one error in paginate() in src/api/pages.py. Before you finish, start the reviewer subagent on the files you changed and fix what it finds" --check "python -m pytest -q"
```

### Limit which children an agent may start, and what the tree may spend

Use this for a long task where delegation should stay small: this agent may
start only `explore` and `reviewer`, and the token cap covers the parent and
every child together.

```yaml title=".agent/agents/lead.yaml"
version: 1
extends: garuda/build
tools:
  subagents: [explore, reviewer]
```

```bash
garuda agent check lead
garuda run --agent lead --max-run-tokens 400000 -t "Find where request timeouts are set, then make them configurable"
```

## In a workflow

Subagents run inside one native session. In a workflow, separate steps on
separate roles do the same job across harnesses, and a role can
[consult](../guides/harness-and-workflows.md) another. A native role can
still use subagents within its step. External harnesses have their own
subagent features (Claude Code's `Task`), which Garuda does not control. See
[Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "Delegation costs model calls"
    - Each child launch costs model calls; the launch limit and turn budget
      stop runaway delegation, not cost by themselves. Add
      [`--max-run-tokens` or `--max-run-cost-usd`](budgets-and-checks.md#cap-tokens-and-cost)
      to cap the whole tree.
    - `handoff: full` copies the whole conversation into the child; prefer
      `brief`.

!!! note "Collection needs a bound model"
    Collection needs a collection model bound in your settings; without one,
    `delegate_collection` is not offered.

## Next steps

<div class="grid cards" markdown>

-   :material-robot: **Agent definitions**

    ---

    Write the child agents, and say which ones a parent may start.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md#tools)

-   :material-play-circle: **The packaged agents**

    ---

    See what `explore`, `plan`, `reviewer` and `investigate` can do.

    [:octicons-arrow-right-24: Modes](modes.md#the-packaged-agents)

-   :material-brain: **Context management**

    ---

    Other ways to keep a long run inside the context window.

    [:octicons-arrow-right-24: Context management](context.md)

</div>

More: [CLI reference: `garuda run`](../reference/cli.md#garuda-run) ·
[Configuration reference](../reference/configuration.md) ·
[Investigate without filling the main conversation](../use-cases/explore.md#investigate-without-filling-the-main-conversation) ·
[Add a cheaper model for investigation](../use-cases/advanced.md#add-a-cheaper-model-for-investigation)
