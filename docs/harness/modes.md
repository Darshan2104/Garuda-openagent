# Modes

Read-only, plan and build modes, and what each one allows. Two settings shape
a run's behaviour: the **run mode** (`--mode`) decides how much checking
happens before work counts as done, and the **agent** (`--agent`) decides the
instructions, tools and permissions. Garuda ships `build`, `plan` and
`explore` agents for the three common jobs.

## When to use it

| You want to | Use |
|---|---|
| Change code (the default) | `garuda run -t "..."` (agent `build`, mode `interactive`) |
| Ask questions without changing anything | `--mode readonly`, or `--agent explore` for fast searches |
| Agree on a plan before building | `--agent plan`, then resume with `build` |
| Make the agent prove its work before it stops | `--mode eval` or `--mode rigorous` |

## Quick example

```bash
garuda run --mode readonly -t "Explain how errors are reported to the user"
garuda run --agent plan -t "Plan how to add rate limiting to the public API"
garuda run --resume latest -t "Implement the plan"
```

## How to use it

### Run modes

| `--mode` | Completion checks | Permissions | Extra cost |
|---|---|---|---|
| `interactive` (default; `standard` is an alias) | Only the structural check that `task_complete` carries a summary | The agent's own | None |
| `readonly` | As `interactive` | Forced to `readonly` | None |
| `eval` | Acceptance criteria, an LLM judge, discriminating and stable evidence, a side-effect sweep | The agent's own | About two model calls per completion attempt, plus re-running checks |
| `rigorous` | Everything in `eval`, plus a plan, execute, critique and repair cycle | The agent's own | More than `eval` |

If a completion check fails, the agent goes back to work instead of
finishing. In `eval`, the agent resolves each acceptance criterion with the
`contract` tool before `task_complete` is accepted. Rigorous mode shares one
deadline across planning, execution, critique and repairs.

```bash
garuda run --mode eval -t "Make tests/test_parser.py pass without changing the tests"
garuda run --mode rigorous -t "Fix the date parsing bug and show evidence that it is fixed"
```

Settings apply in this order, later ones winning: built-in defaults, the run
mode's preset, fields the agent definition sets explicitly, then command-line
flags. Two consequences:

- `--mode readonly` forces read-only permissions even over an agent that sets
  `yolo`. A later explicit `--permission-mode` still wins, so don't combine
  `--mode readonly` with a looser `--permission-mode` and call the result
  read-only.
- An agent that explicitly turns a check on (for example
  `completion.acceptance_contract: true`) keeps it under `interactive`.

An agent definition sets its default with `completion.mode`; `--mode`
overrides it for one run.

### The packaged agents

| Agent | Permissions | Turn limit | Tools | Use it for |
|---|---|---|---|---|
| `build` (default) | `smart` | 200 | All core tools: shell, files, edits, search, web, documents, buffers, subagents | Implementation work |
| `plan` | `readonly` | 100 | `bash`, `read_file`, `grep`, `glob`, `ls` | Read-only analysis that ends with a plan |
| `explore` | `readonly` | 50 | Read and search tools, document and image readers | Fast "where is…" questions |
| `reviewer` | `readonly` | (default) | `bash`, `read_file` | Read-only code review; usually started as a subagent |
| `investigate` | `readonly` (extends `explore`) | 40 | As `explore` | A subagent that returns a validated evidence report ([Subagents](subagents.md#the-investigate-subagent)) |
| `harbor` | `yolo` | 200 | Shell and file tools | Benchmarks inside an isolated container only |
| `consult` | `readonly` | 4 | `read_file`, `grep`, `glob`, `ls` | Answering a consulted role's question in a workflow |

`plan` and `explore` deny `write_file` and `edit` by rule; their shell runs
only side-effect-free inspection commands. `garuda agent list` shows every
agent you can use, and `garuda agent show NAME` shows one's effective
settings:

```bash
garuda agent list
garuda agent show garuda/plan
```

To change a packaged agent, extend it in your own definition
([Agent definitions](agent-definitions.md)).

### Plan, then build

```bash
garuda run --agent plan --name rate-plan -t "Plan rate limiting for the public API. List files and tests"
garuda run --resume rate-plan -t "Implement the plan"
```

`--resume` continues the conversation under the default `build` agent. To
keep the new run's context small, start fresh and attach only the plan's
brief instead: `garuda run -t "Implement the plan in @rate-plan"`.

### Check that nothing changed

`--mode readonly` screens what the agent asks to do. To have Garuda also
compare the workspace before and after, use
[`--no-edits`](workspaces.md#check-that-a-run-changed-nothing).

## In a workflow

A native role's `permissions` sets the permission mode, and a role can name an
agent with `agent:`. The run-mode checks (`eval`, `rigorous`) are native-loop
features: on an external runtime `garuda run --mode eval` refuses with
`run.options_unsupported`. See [Workflows](../workflows/index.md).

## Limits and gotchas

- Read-only is a guardrail, not a sandbox: see the
  [read-only gaps](permissions.md#read-only-gaps).
- Read-only shell commands exclude interpreters, build tools, test runners,
  `find` and `git`. To review a diff, save it to a file first.
- `eval` and `rigorous` cost extra model calls on every completion attempt.
- A project's own agent cannot turn off the completion verifier, or the
  acceptance contract in `eval` or `rigorous` (`agent.required_gate`).

## See also

- [CLI reference: `garuda run`](../reference/cli.md#garuda-run),
  [Configuration reference](../reference/configuration.md)
- Tutorials: [Explore safely](../use-cases/explore.md),
  [Make Garuda prove the fix](../use-cases/change-code.md#make-garuda-prove-the-fix)
- [Permissions](permissions.md), [Agent definitions](agent-definitions.md),
  [Budgets and acceptance checks](budgets-and-checks.md)
