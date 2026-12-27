# Features

The tools that sit beside the native harness and workflows: a dashboard to watch and control runs, usage and diagnostics to inspect them, and ways to automate Garuda from scripts, CI and other programs.

Garuda has two main parts: the [native harness](../harness/index.md) (Garuda's
own agent loop, `garuda run` and `garuda chat`) and
[multi-agent workflows](../workflows/index.md) (roles and flows in
`garuda.yaml` that run steps on Claude Code, Codex or the native harness).
The pages in this section sit beside both. Each one stands alone.
[What Garuda offers](../overview/key-features.md) shows every feature of all
three parts on one page.

## Quick example

Open the dashboard on your past runs. It changes nothing.

```bash
garuda web --read-only
```

Then check that your setup is healthy:

```bash
garuda doctor
```

## What is here

Each card says which part it relates to. **Native harness** means the page is
about Garuda's own loop, which needs a provider API key. **Workflows** means
it is about `garuda.yaml` flows. **Both** means it applies to either.

### Watch and inspect

<div class="grid cards" markdown>

-   :material-monitor-dashboard: **Web dashboard**

    ---

    <span class="gd-pill">Both</span>

    A local browser view of runs, sessions, flows, approvals, usage and
    setup, plus chat with the native agent or a logged-in harness.

    [:octicons-arrow-right-24: Open the guide](../guides/web-dashboard.md)

-   :material-cursor-default-click-outline: **Command builder**

    ---

    <span class="gd-pill">Native harness</span> <span class="gd-pill">Single runs on an external harness</span>

    Click through choices to build one `garuda run` command.

    [:octicons-arrow-right-24: Build a command](../guides/command-builder.md)

-   :material-cash-multiple: **Usage, cost and limits**

    ---

    <span class="gd-pill">Both</span>

    The usage ledger, known and unknown cost, provider limit readings, spend
    caps and study traces.

    [:octicons-arrow-right-24: See usage](usage-and-limits.md)

-   :material-stethoscope: **Diagnostics**

    ---

    <span class="gd-pill">Both</span>

    `garuda doctor`, `garuda config show` and `garuda config check`, and the
    usual first-run failures.

    [:octicons-arrow-right-24: Find the problem](diagnostics.md)

</div>

### Automate

<div class="grid cards" markdown>

-   :material-console: **CI and scripts**

    ---

    <span class="gd-pill">Both</span>

    Exit codes, JSON output, checks and budgets for shell scripts, your own
    cron jobs and CI.

    [:octicons-arrow-right-24: Script Garuda](ci-and-scripts.md)

-   :material-source-pull: **GitHub Action**

    ---

    <span class="gd-pill">Workflows</span>

    Label an issue and Garuda opens a reviewed pull request from a
    GitHub-hosted runner.

    [:octicons-arrow-right-24: Set it up](github-action.md)

-   :material-calendar-clock: **Triggers**

    ---

    <span class="gd-pill">Workflows</span>

    Run a flow on a schedule, for a GitHub pull request or issue, or from a
    webhook: once each time, with a history and a message when it could not start.

    [:octicons-arrow-right-24: Set one up](triggers.md)

-   :material-clock-check-outline: **Scheduled recovery**

    ---

    <span class="gd-pill">Workflows</span>

    Continue Codex and Claude Code flows after their usage limit resets, on
    an hourly schedule.

    [:octicons-arrow-right-24: Turn it on](scheduled-recovery.md)

-   :material-format-list-numbered: **Recipes**

    ---

    <span class="gd-pill">Native harness</span>

    A fixed list of native agent steps in a YAML file, with parameters.

    [:octicons-arrow-right-24: Write a recipe](recipes.md)

-   :material-api: **HTTP service and ACP server**

    ---

    <span class="gd-pill">Native harness</span>

    Submit native runs over JSON-RPC HTTP, or use Garuda as the agent in an
    ACP editor.

    [:octicons-arrow-right-24: Serve Garuda](http-and-acp-server.md)

-   :material-call-split: **Routing and handoff**

    ---

    <span class="gd-pill">Both</span>

    Pick the starting runtime by rule, skip a harness at its limit, move a
    session to another runtime.

    [:octicons-arrow-right-24: Route tasks](routing-and-handoff.md)

</div>

### Benchmarks and evaluation

<div class="grid cards" markdown>

-   :material-chart-box-outline: **Benchmarks and evaluation**

    ---

    <span class="gd-pill">Native harness</span>

    Benchmark runs, recorded trajectories and evaluation reports.

    [:octicons-arrow-right-24: Overview](../evaluation/index.md)

-   :material-console-line: **Terminal-Bench**

    ---

    Garuda's Terminal-Bench results with a plan → build → review flow, and
    how to run the benchmark yourself.

    [:octicons-arrow-right-24: Open](../evaluation/terminal-bench.md)

-   :material-table: **SpreadsheetBench**

    ---

    Run the SpreadsheetBench tasks through Harbor.

    [:octicons-arrow-right-24: Open](../evaluation/spreadsheet-bench.md)

-   :material-file-document-outline: **PDF and OfficeQA**

    ---

    Run document-reading benchmarks through Harbor.

    [:octicons-arrow-right-24: Open](../evaluation/pdf-officeqa.md)

-   :material-source-branch: **Dual-model routing**

    ---

    Compare a single-model baseline with a dual-model or routed
    configuration on the same tasks.

    [:octicons-arrow-right-24: Open](../evaluation/dual-model-routing.md)

</div>

## Pick a page by task

| You want to | Go to |
|---|---|
| Run a flow every night on your own computer | [Triggers](triggers.md) |
| Review your team's pull requests on your own computer | [Triggers from GitHub](triggers.md#github-pull-requests-and-issues) |
| Run Garuda in a GitHub Actions job or a script | [CI and scripts](ci-and-scripts.md) |
| Turn a labelled issue into a reviewed pull request | [GitHub Action](github-action.md) |
| Let a flow that hit a Claude Code or Codex limit continue on its own | [Scheduled recovery](scheduled-recovery.md) |
| Call Garuda from another program over the network | [HTTP service and ACP server](http-and-acp-server.md) |
| Call Garuda from Python | [Python SDK](../sdk/index.md) |
| Send some tasks to Codex and the rest to the native harness | [Routing and handoff](routing-and-handoff.md) |
| See how many tokens and how much money runs used | [Usage, cost and limits](usage-and-limits.md) |
| Find out why a first run fails | [Diagnostics](diagnostics.md) |
| Watch runs and answer approvals in a browser | [Web dashboard](../guides/web-dashboard.md) |

## What Garuda runs by itself

!!! note "Two timers, both off until you turn them on"
    `garuda triggers enable` starts your flows on a schedule or from GitHub
    ([Triggers](triggers.md)). `garuda recovery enable` checks once an hour for
    flows that wait for a usage limit
    ([Scheduled recovery](scheduled-recovery.md)). To run a single task on a
    timetable, or to use your own scheduler, call the CLI from cron, a CI system
    or any job runner. See [CI and scripts](ci-and-scripts.md).

## Next steps

<div class="grid cards" markdown>

-   :material-school-outline: **Tutorials**

    ---

    Step-by-step recipes, from easy to hard.

    [:octicons-arrow-right-24: Open](../use-cases/index.md)

-   :material-book-open-variant: **CLI reference**

    ---

    Every command and flag.

    [:octicons-arrow-right-24: Open](../reference/cli.md)

-   :material-cog-outline: **Configuration reference**

    ---

    Every `garuda.yaml` key.

    [:octicons-arrow-right-24: Open](../reference/configuration.md)

-   :material-view-list-outline: **Feature index**

    ---

    Every feature on one page.

    [:octicons-arrow-right-24: Open](../reference/features.md)

</div>
