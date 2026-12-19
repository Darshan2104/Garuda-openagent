# More features

Garuda has two main parts: the [native harness](../harness/index.md) (Garuda's
own agent loop, `garuda run` and `garuda chat`) and
[multi-agent workflows](../workflows/index.md) (roles and flows in
`garuda.yaml` that run steps on Claude Code, Codex or the native harness).
The pages in this section sit beside both. Each one stands alone.
[What Garuda offers](../overview/key-features.md) shows every feature of all
three parts on one page.

## What is here

| Page | What it gives you | Relates to |
|---|---|---|
| [Web dashboard](../guides/web-dashboard.md) | A local browser view of runs, sessions, flows, approvals, usage and setup, plus chat with the native agent | Both |
| [Command builder](../guides/command-builder.md) | Click through choices to build one `garuda run` command | Harness, and single runs on an external harness |
| [Scheduled recovery](scheduled-recovery.md) | Continue Codex and Claude Code flows after their usage limit resets, on an hourly schedule | Workflows |
| [CI and scripts](ci-and-scripts.md) | Exit codes, JSON output, checks and budgets for shell scripts, your own cron jobs and CI | Both |
| [GitHub Action](github-action.md) | Label an issue and Garuda opens a reviewed pull request from a GitHub-hosted runner | Workflows |
| [Recipes](recipes.md) | A fixed list of native agent steps in a YAML file, with parameters | Harness |
| [HTTP service and ACP server](http-and-acp-server.md) | Submit native runs over JSON-RPC HTTP, or use Garuda as the agent in an ACP editor | Harness |
| [Routing and handoff](routing-and-handoff.md) | Pick the starting runtime by rule, skip a harness at its limit, move a session to another runtime | Both |
| [Usage, cost and limits](usage-and-limits.md) | The usage ledger, known and unknown cost, provider limit readings, spend caps, study traces | Both |
| [Diagnostics](diagnostics.md) | `garuda doctor`, `garuda config show` and `garuda config check`, and the usual first-run failures | Both |
| [Benchmarks and evaluation](../evaluation/index.md) | Benchmark runs, recorded trajectories and evaluation reports | Harness |

"Harness" means the page is about Garuda's own loop, which needs a provider
API key. "Workflows" means it is about `garuda.yaml` flows. "Both" means it
applies to either.

## Pick a page by task

| You want to | Go to |
|---|---|
| Run Garuda every night, or in a GitHub Actions job | [CI and scripts](ci-and-scripts.md) |
| Turn a labelled issue into a reviewed pull request | [GitHub Action](github-action.md) |
| Let a flow that hit a Claude Code or Codex limit continue on its own | [Scheduled recovery](scheduled-recovery.md) |
| Call Garuda from another program over the network | [HTTP service and ACP server](http-and-acp-server.md) |
| Call Garuda from Python | [Python SDK](../sdk/index.md) |
| Send some tasks to Codex and the rest to the native loop | [Routing and handoff](routing-and-handoff.md) |
| See how many tokens and how much money runs used | [Usage, cost and limits](usage-and-limits.md) |
| Find out why a first run fails | [Diagnostics](diagnostics.md) |

## Garuda has no general scheduler

The only scheduled job Garuda installs is the hourly quota-recovery check.
Garuda does not run tasks on a timetable by itself. To run a task or a flow on
your own schedule, call the CLI from cron, a CI system or any job runner. See
[CI and scripts](ci-and-scripts.md).

## See also

- [CLI reference](../reference/cli.md): every command and flag.
- [Configuration reference](../reference/configuration.md): every `garuda.yaml` key.
- [Feature index](../reference/features.md): every feature on one page.
- [Use cases](../use-cases/index.md): step-by-step tutorials.
