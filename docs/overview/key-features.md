# What Garuda offers

Every feature Garuda has today on one page, as cards that link to the details, and what is not supported yet.

Garuda has two main parts. The **native harness** runs one agent on one task,
with its tools, permissions, workspace and session. **Workflows** run several
agents as roles in a flow: one plans, one builds, one reviews. Around both
sit features to watch, script, diagnose and measure your runs, and a Python
SDK.

Each card below is one thing Garuda gives you. Select a card's link for the
full page. New here? Start with the [Quickstart](quickstart.md), then
[Harness and workflows together](../guides/harness-and-workflows.md). For a
command to try for every feature, see the
[Feature index](../reference/features.md).

## Quick example

Two commands show the two parts. The first runs one agent on the native
harness and verifies its work with your tests. The second runs a planner, a
coder and a reviewer as a flow.

```bash
garuda run -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
garuda flow run plan-build-review -t "Add a /health endpoint, with a test"
```

## Native harness

One agent on one task. Section: [Native harness](../harness/index.md).

<div class="grid cards" markdown>

-   :material-robot: **Garuda's own agent**

    ---

    Garuda's own agent loop (the native harness), on any LiteLLM provider with
    an API key, or on a local OpenAI-compatible model server with no key.

    [:octicons-arrow-right-24: Models and providers](../harness/models.md) ·
    [Use a local model](../harness/models.md#use-a-local-model)

-   :material-console: **`garuda run` and `garuda chat`**

    ---

    Run one task headless, or work turn by turn and approve risky actions
    yourself.

    [:octicons-arrow-right-24: Run and chat](../harness/run-and-chat.md)

-   :material-folder-lock: **Workspaces**

    ---

    Run commands locally, in tmux, in the OS sandbox, in Docker, on a remote
    Docker host or in a container you already run. A Git worktree keeps
    parallel edits apart.

    [:octicons-arrow-right-24: Workspaces and sandboxes](../harness/workspaces.md)

-   :material-shield-check: **Permissions and approvals**

    ---

    Every tool call is allowed, asked about or denied by your mode and rules.
    Answer a parked approval from another terminal with `garuda approvals`.

    [:octicons-arrow-right-24: Permissions](../harness/permissions.md) ·
    [Approvals](../harness/sessions.md#answer-approvals-from-elsewhere)

-   :material-tune: **Modes**

    ---

    Read-only, plan and build agents, and run modes that decide how much
    checking happens before work counts as done.

    [:octicons-arrow-right-24: Modes](../harness/modes.md)

-   :material-tools: **Tools, MCP and language servers**

    ---

    Files, edits, shell, search, web and documents; tools from MCP servers;
    language servers for code navigation and diagnostics; your own Python
    tools.

    [:octicons-arrow-right-24: Built-in tools](../harness/tools.md) ·
    [MCP](../harness/mcp.md) ·
    [Language servers](../harness/language-servers.md) ·
    [Python tools](../harness/python-tools.md)

-   :material-web: **Browser tool**

    ---

    An optional tool that reads and operates pages in your own signed-in
    browser, through a local browser bridge.

    [:octicons-arrow-right-24: Browser tool](../harness/browser.md)

-   :material-book-open-variant: **Skills, hooks and project instructions**

    ---

    Teach the agent your project with `AGENTS.md`, give it procedures it loads
    on demand, and block or log tool calls with hooks.

    [:octicons-arrow-right-24: Project instructions](../harness/project-instructions.md) ·
    [Skills](../harness/skills.md) ·
    [Hooks](../harness/hooks.md)

-   :material-account-multiple: **Subagents**

    ---

    The agent hands part of a task to a child agent, which works in its own
    context and returns a short result.

    [:octicons-arrow-right-24: Subagents](../harness/subagents.md)

-   :material-file-cog: **Agent definitions**

    ---

    One file that fixes an agent's instructions, tools, permissions, limits
    and model, so every run of it behaves the same.

    [:octicons-arrow-right-24: Agent definitions](../harness/agent-definitions.md)

-   :material-brain: **Memory notes**

    ---

    An agent proposes notes to remember. Nothing changes until you accept a
    proposal with `garuda memory`.

    [:octicons-arrow-right-24: Memory notes](../harness/memory.md)

-   :material-history: **Sessions**

    ---

    Every run is saved with its events, usage and changes. Inspect it, resume
    it, fork it from an earlier point, or hand it to another harness.

    [:octicons-arrow-right-24: Sessions](../harness/sessions.md) ·
    [Handoff](../features/routing-and-handoff.md)

-   :material-check-decagram: **Budgets and acceptance checks**

    ---

    Cap time, turns and spend. A run is *verified* only when a check you trust,
    such as your test suite, passes.

    [:octicons-arrow-right-24: Budgets and checks](../harness/budgets-and-checks.md)

-   :material-text-box-search: **Context management**

    ---

    Keeps a long task inside the model's context window: large output stays
    out of the conversation and history is summarized only when needed.

    [:octicons-arrow-right-24: Context management](../harness/context.md)

</div>

## Workflows

Several agents on one task. Section: [Workflows](../workflows/index.md).

<div class="grid cards" markdown>

-   :material-connection: **External harnesses over ACP**

    ---

    Run Claude Code, Codex, Cursor, OpenCode, Pi, Goose or oh-my-pi through
    the Agent Client Protocol, with your own login.
    <span class="gd-pill gd-pill--brand">No API key</span>

    [:octicons-arrow-right-24: Use your subscriptions](../workflows/subscriptions.md) ·
    [Connecting harnesses](../guides/external-harnesses.md)

-   :material-account-group: **Roles**

    ---

    Name a job in `garuda.yaml` (planner, coder, reviewer) and pin it to an
    exact harness, model, effort and permissions.

    [:octicons-arrow-right-24: Roles](../workflows/roles.md)

-   :material-swap-horizontal: **Fallbacks and consults**

    ---

    A role can list fallbacks to start on when its harness is not installed,
    logged out, at its usage limit or no longer offers the model. A native
    role can ask another role one read-only question mid-task.

    [:octicons-arrow-right-24: Fallbacks](../workflows/roles.md#fallbacks) ·
    [Consults](../workflows/roles.md#consults)

-   :material-eye-lock: **Read-only roles**

    ---

    A planner or reviewer on an external harness that cannot edit: confined
    in a Docker image you build, or, if you opt in, on a separated copy
    without Docker.

    [:octicons-arrow-right-24: Read-only roles](../workflows/roles.md#read-only-roles-run-in-docker) ·
    [Without Docker](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier)

-   :material-sitemap: **Flows and step kinds**

    ---

    A flow is a list of steps. A step is a role, a parallel group, a delegate
    step (research or edit mode), an orchestrate step, a sign-off by you, or a
    check command.

    [:octicons-arrow-right-24: Defining a flow](../workflows/defining-flows.md#steps)

-   :material-file-document-multiple: **Artifacts**

    ---

    Steps hand each other typed results: `plan`, `patch`, `review`,
    `findings`, `notes` and `summary`. Garuda stores and checks each one.

    [:octicons-arrow-right-24: Artifacts](../workflows/defining-flows.md#artifacts-inputs-and-outputs)

-   :material-text-box-plus-outline: **Flows from a description**

    ---

    Say in plain words what you want. `garuda flow new` drafts the flow with
    one of your roles, checks it, shows it, and adds it after your yes.

    [:octicons-arrow-right-24: Describe a flow](../workflows/describe-a-flow.md)

-   :material-repeat: **Review loops**

    ---

    An independent reviewer on another harness or model reviews a step. If it
    asks for changes, that step runs again with the findings.

    [:octicons-arrow-right-24: Review loops](../workflows/defining-flows.md#review-loops)

-   :material-source-branch-check: **Check steps and branching**

    ---

    A step that runs a command, such as your tests, and sends the flow to
    another step on pass or fail: "fix until the tests pass" as one flow. Off
    unless you turn it on.

    [:octicons-arrow-right-24: Branch on a step result](../workflows/defining-flows.md#branch-on-a-step-result) ·
    [Check steps](../workflows/defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail)

-   :material-message-text: **Step prompts**

    ---

    Give a step its own instructions, and see exactly what Garuda adds to the
    prompt: earlier artifacts, the diff of a patch, review packets.

    [:octicons-arrow-right-24: Prompting](../workflows/prompting.md)

-   :material-package-variant: **Eleven packaged flows**

    ---

    `plan-only`, `reviewed-plan`, `dual-review`, `research`, `pair`,
    `plan-build-review`, `scout-plan-build-review`, `gated-build`,
    `team-build`, `split-build-review` and `orchestrate`, each with a diagram.

    [:octicons-arrow-right-24: Packaged flows](../workflows/starters.md#packaged-flows)

-   :material-rocket-launch: **Starters**

    ---

    Guided journeys (plan a change, build and review, ask a role) that show a
    preview and the equivalent command before they run.

    [:octicons-arrow-right-24: Starters](../workflows/starters.md#the-starters)

-   :material-folder-play: **Examples gallery**

    ---

    Copy-paste configurations with expected output: one agent on Claude Code,
    review loops, parallel reviewers, long runs, mixed harnesses.

    [:octicons-arrow-right-24: Examples gallery](../workflows/examples.md) ·
    [Build your own workflow](../workflows/build-your-own.md)

-   :material-check-all: **Checked flows**

    ---

    Add `--check "python -m pytest -q"` and the flow's result counts only when
    your checks pass on the final workspace.

    [:octicons-arrow-right-24: Checked flows](../workflows/checked-flows.md)

-   :material-magnify: **Research flows**

    ---

    A lead splits a question, researchers search the web at the same time,
    and a citer adds citations to the summary.

    [:octicons-arrow-right-24: Research flows](../workflows/research-flows.md)

-   :material-call-split: **Parallel editing**

    ---

    A lead splits a task into parts with separate paths, coders edit them at
    once, and Garuda combines their changes. Off unless you turn it on.

    [:octicons-arrow-right-24: Parallel editing](../workflows/defining-flows.md#parallel-editing)

-   :material-account-network: **Dynamic workflows**

    ---

    List agents on any harness and model and give the task: a lead agent
    splits it, hands out the parts, calls agents back and writes the summary.
    Off unless you turn it on.

    [:octicons-arrow-right-24: Orchestrate](../workflows/orchestrate.md) ·
    [Tutorial](../use-cases/dynamic-workflow.md)

-   :material-hand-back-right: **Sign-off steps**

    ---

    The flow stops and waits for you to approve a plan before the expensive
    step runs. Off unless you turn it on.

    [:octicons-arrow-right-24: Sign-off steps](../workflows/defining-flows.md#sign-off-steps)

-   :material-timer-sand: **Long-running steps**

    ---

    One step works for hours: a turn loop, fresh sessions that start from a
    brief, checkpoints, a silence watchdog, and hour and turn limits.

    [:octicons-arrow-right-24: Long-running steps](../workflows/long-running-steps.md)

-   :material-shield-alert: **Flow protections**

    ---

    One setting, `flows.protections`, adds safe defaults: a silence watchdog
    for a harness that hangs, a wait on network and provider outages, a retry
    of a failed read-only step, and a stop for an agent that repeats the same
    failing call. Off unless you turn it on.

    [:octicons-arrow-right-24: Protections](../workflows/defining-flows.md#protections-flowsprotections)

-   :material-source-branch: **Worktree flows and checkpoints**

    ---

    Run a flow in its own Git worktree, with a checkpoint after every step
    attempt that `garuda flow rollback` can restore.

    [:octicons-arrow-right-24: Worktree isolation and checkpoints](../workflows/long-running-steps.md#worktree-isolation-and-checkpoints)

-   :material-restart: **Resume and quarantine**

    ---

    `garuda flow resume` continues after the last finished step and never
    runs a finished step again. An interrupted step that Garuda cannot prove
    is over is quarantined: it is never run again.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

-   :material-pause-circle: **Quota pause and auto-resume**

    ---

    A checked flow waits out a Claude usage limit and goes on. An hourly job
    you turn on continues eligible flows that stopped on a Claude or Codex
    limit.

    [:octicons-arrow-right-24: Usage limits](../workflows/recovery.md#usage-limits) ·
    [Scheduled recovery](../features/scheduled-recovery.md)

-   :material-eye: **Run, watch and notifications**

    ---

    Follow a flow from any shell with `garuda flow show`, and get a desktop
    or webhook message when it stops or waits for you.

    [:octicons-arrow-right-24: Run, watch and resume](../workflows/run-watch-resume.md) ·
    [Notifications](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits)

-   :material-coffee: **Keep the machine awake**

    ---

    Stop the computer from sleeping while a flow runs, and stop the processes
    a step left behind. Off unless you turn it on.

    [:octicons-arrow-right-24: Keep the machine awake](../workflows/run-watch-resume.md#keep-the-machine-awake) ·
    [Leftover processes](../workflows/run-watch-resume.md#stop-a-steps-leftover-processes)

-   :material-source-pull: **Publish and follow a pull request**

    ---

    Push an approved worktree flow as a pull request, then let failing CI or
    review comments start a new reviewed round. Off unless you turn it on.

    [:octicons-arrow-right-24: Publish and follow](../workflows/publish-and-follow.md)

</div>

## Features

Watch, script, diagnose and measure. Section: [Features](../features/index.md).

<div class="grid cards" markdown>

-   :material-monitor-dashboard: **Web dashboard**

    ---

    A local browser view of what needs you, every run and its result, usage
    and logins. Start or resume flows, answer approvals, log in to a harness,
    and chat with a native model or a logged-in harness.

    [:octicons-arrow-right-24: Web dashboard](../guides/web-dashboard.md) ·
    [Chat on a runtime](../guides/web-dashboard.md#chat-on-a-runtime)

-   :material-server: **`garuda serve` and the ACP server**

    ---

    Submit native runs over JSON-RPC HTTP, or use Garuda as the agent in an
    ACP-capable editor.

    [:octicons-arrow-right-24: HTTP service and ACP server](../features/http-and-acp-server.md)

-   :material-script-text: **Recipes**

    ---

    A YAML file of native agent steps with parameters, run in order with
    `garuda recipe run`.

    [:octicons-arrow-right-24: Recipes](../features/recipes.md)

-   :material-stethoscope: **Diagnostics**

    ---

    `garuda doctor` checks your set-up. `garuda config check --probe` asks
    each harness whether it really offers the model, effort and mode a role
    names, and `garuda config check` gives advice on a flow that is valid but
    weak.

    [:octicons-arrow-right-24: Diagnostics](../features/diagnostics.md) ·
    [Design advice](../workflows/defining-flows.md#design-advice)

-   :material-auto-fix: **`garuda init`**

    ---

    Finds the harnesses on your `PATH` and proposes a `garuda.yaml` with
    `scout`, `planner`, `coder` and `reviewer` roles. `--flows NAME,...` (or
    `all`) adds every role and opt-in setting those packaged flows need, with
    independent reviewers where possible.

    [:octicons-arrow-right-24: Set up roles](../workflows/roles.md#set-up-roles-with-garuda-init)

-   :material-routes: **Routing and handoff**

    ---

    Pick the starting runtime by rule, skip a harness at its usage limit, and
    move a session to another runtime.

    [:octicons-arrow-right-24: Routing and handoff](../features/routing-and-handoff.md)

-   :material-chart-line: **Usage, cost and limits**

    ---

    A usage ledger, provider limit readings, spend caps and study traces.

    [:octicons-arrow-right-24: Usage, cost and limits](../features/usage-and-limits.md)

-   :material-cog-play: **CI and scripts**

    ---

    Stable exit codes and JSON output for shell scripts, cron jobs and CI.

    [:octicons-arrow-right-24: CI and scripts](../features/ci-and-scripts.md)

-   :material-source-pull: **GitHub Action**

    ---

    Label an issue and get a reviewed pull request, run on a GitHub-hosted
    runner.

    [:octicons-arrow-right-24: GitHub Action](../features/github-action.md)

-   :material-timer-play-outline: **Triggers**

    ---

    Start a flow by itself: on a schedule, from a GitHub pull request or
    issue, or from a webhook. Off unless you turn it on.

    [:octicons-arrow-right-24: Triggers](../features/triggers.md)

-   :material-calendar-clock: **Scheduled recovery**

    ---

    An hourly job (cron, or a LaunchAgent on macOS) that continues eligible
    flows after a Claude or Codex usage limit resets. Off unless you turn it
    on.

    [:octicons-arrow-right-24: Scheduled recovery](../features/scheduled-recovery.md)

-   :material-gesture-tap-button: **Command builder**

    ---

    Click through choices to build one `garuda run` command.

    [:octicons-arrow-right-24: Command builder](../guides/command-builder.md)

-   :material-flask: **Evaluation**

    ---

    Run benchmarks such as Terminal-Bench through Harbor, and export recorded
    runs as trajectories.

    [:octicons-arrow-right-24: Evaluation](../evaluation/index.md) ·
    [Terminal-Bench](../evaluation/terminal-bench.md) ·
    [SpreadsheetBench](../evaluation/spreadsheet-bench.md) ·
    [PDF and OfficeQA](../evaluation/pdf-officeqa.md)

</div>

## SDK

Garuda from Python code. Section: [Python SDK](../sdk/index.md).

<div class="grid cards" markdown>

-   :material-language-python: **Run the harness from Python**

    ---

    One task or a multi-turn conversation, with the answer as a Python
    object. Every SDK run is saved as a session.

    [:octicons-arrow-right-24: Run the harness](../sdk/harness.md) ·
    [Conversations](../sdk/conversations.md)

-   :material-puzzle: **AgentSpec and custom tools**

    ---

    Describe an agent in code and give it your own Python tools.

    [:octicons-arrow-right-24: AgentSpec and custom tools](../sdk/agentspec-and-tools.md)

-   :material-connection: **External harnesses from Python**

    ---

    Run Claude Code or Codex from your program with their own login and no
    API key.

    [:octicons-arrow-right-24: Run an external harness](../sdk/external-harness.md)

-   :material-sitemap: **Workflows from Python**

    ---

    Start, follow and resume flows with `Flows`.

    [:octicons-arrow-right-24: Run workflows from Python](../sdk/workflows.md)

-   :material-broadcast: **Events, streaming and errors**

    ---

    Typed events while a run works, live model output, and errors you can
    catch.

    [:octicons-arrow-right-24: Events, streaming and errors](../sdk/events-and-errors.md) ·
    [Examples](../sdk/examples.md)

</div>

## Not supported yet

These are known gaps.

A checked flow runs step retries, parallel groups (`dual-review`, `team-build`)
and `on_result` routes only when you turn on
[`approvals.owned_shapes`](../reference/configuration.md#approvals) (off by
default). A flow started from the dashboard needs it for parallel groups and
routes. Otherwise they are refused (`flow.retries_unsupported`,
`flow.parallel_verification_unavailable`, `flow.branching_unsupported`). Check
steps run in neither. See
[Retries, parallel groups and branching](../workflows/checked-flows.md#retries-parallel-groups-and-branching).

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Quickstart**

    ---

    Install Garuda and run your first task in about five minutes.

    [:octicons-arrow-right-24: Quickstart](quickstart.md)

-   :material-package-variant: **Packaged flows**

    ---

    Pick a ready-made flow from its diagram.

    [:octicons-arrow-right-24: Packaged flows](../workflows/starters.md#packaged-flows)

-   :material-frequently-asked-questions: **FAQ**

    ---

    Short answers to the questions people ask first.

    [:octicons-arrow-right-24: FAQ](faq.md)

</div>
