# What Garuda offers

Garuda has two main parts. The **harness** runs one agent on one task, with
its tools, permissions, workspace and session. **Workflows** run several
agents as roles in a flow: one plans, one builds, one reviews. Around both
sit tools to watch, script, diagnose and measure your runs.

Each card below is one thing Garuda gives you. Select a card's link for the
full page. New here? Start with the [Quick start](quickstart.md), then
[Harness and workflows together](../guides/harness-and-workflows.md). For a
command to try for every feature, see the
[Feature index](../reference/features.md).

## Harness: one agent on one task

<div class="grid cards" markdown>

-   :material-connection: **External harnesses over ACP**

    ---

    Run Claude Code, Codex, Cursor, OpenCode, Pi, Goose or oh-my-pi through
    the Agent Client Protocol, with your own login. No API key needed.

    [:octicons-arrow-right-24: Connecting harnesses](../guides/external-harnesses.md)

-   :material-robot: **Garuda's native loop**

    ---

    Garuda's own agent loop, on any LiteLLM provider with an API key, or on a
    local OpenAI-compatible model server with no key.

    [:octicons-arrow-right-24: Models and providers](../harness/models.md)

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

## Workflows: several agents on one task

<div class="grid cards" markdown>

-   :material-account-group: **Roles**

    ---

    Name a job in `garuda.yaml` (planner, coder, reviewer) and pin it to an
    exact harness, model, effort and permissions.

    [:octicons-arrow-right-24: Roles](../workflows/roles.md)

-   :material-sitemap: **Flows and step kinds**

    ---

    A flow is a list of steps. A step is a role, a parallel group, a delegate
    step (research or edit mode), a sign-off by you, or a check command.

    [:octicons-arrow-right-24: Defining a flow](../workflows/defining-flows.md#steps)

-   :material-file-document-multiple: **Artifacts**

    ---

    Steps hand each other typed results: `plan`, `patch`, `review`,
    `findings`, `notes` and `summary`. Garuda stores and checks each one.

    [:octicons-arrow-right-24: Artifacts](../workflows/defining-flows.md#artifacts-inputs-and-outputs)

-   :material-repeat: **Review loops**

    ---

    An independent reviewer on another harness or model reviews a step. If it
    asks for changes, that step runs again with the findings.

    [:octicons-arrow-right-24: Review loops](../workflows/defining-flows.md#review-loops)

-   :material-package-variant: **Ten packaged flows**

    ---

    `plan-only`, `reviewed-plan`, `dual-review`, `research`, `pair`,
    `plan-build-review`, `scout-plan-build-review`, `gated-build`,
    `team-build` and `split-build-review`, each with a diagram.

    [:octicons-arrow-right-24: Packaged flows](../workflows/starters.md#packaged-flows)

-   :material-rocket-launch: **Starters**

    ---

    Guided journeys (plan a change, build and review, ask a role) that show a
    preview and the equivalent command before they run.

    [:octicons-arrow-right-24: Starters](../workflows/starters.md#the-starters)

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

-   :material-source-pull: **Publish and follow a pull request**

    ---

    Push an approved worktree flow as a pull request, then let failing CI or
    review comments start a new reviewed round. Off unless you turn it on.

    [:octicons-arrow-right-24: Publish and follow](../workflows/publish-and-follow.md)

</div>

## More features

<div class="grid cards" markdown>

-   :material-monitor-dashboard: **Web dashboard**

    ---

    A local browser view of sessions, flows, approvals, usage and setup.
    Preview starters and start or resume flows.

    [:octicons-arrow-right-24: Web dashboard](../guides/web-dashboard.md)

-   :material-language-python: **Python SDK**

    ---

    Run the harness from Python (one task, a conversation, custom tools,
    typed events), and start, follow and resume flows with `Flows`.

    [:octicons-arrow-right-24: SDK](../sdk/index.md) ·
    [Workflows from Python](../sdk/workflows.md)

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
    names.

    [:octicons-arrow-right-24: Diagnostics](../features/diagnostics.md)

-   :material-auto-fix: **`garuda init`**

    ---

    Finds the harnesses on your `PATH` and proposes a `garuda.yaml` with
    `scout`, `planner`, `coder` and `reviewer` roles.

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

-   :material-gesture-tap-button: **Command builder**

    ---

    Click through choices to build one `garuda run` command.

    [:octicons-arrow-right-24: Command builder](../guides/command-builder.md)

-   :material-flask: **Evaluation**

    ---

    Run benchmarks such as Terminal-Bench through Harbor, and export recorded
    runs as trajectories.

    [:octicons-arrow-right-24: Evaluation](../evaluation/index.md) ·
    [Terminal-Bench](../evaluation/terminal-bench.md)

</div>

## Not supported yet

These are known gaps. Each one is an open issue.

- **Edit-mode delegate steps in checked flows, and delegate steps in
  dashboard starts.** `split-build-review` runs from a terminal only, without
  `--check`, and a dashboard start refuses `research` and
  `split-build-review` (`flow.delegate_verification_unavailable`). A checked
  `research` run works from a terminal on Linux with
  `approvals.owned_delegate: true`.
  [#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172)
- **`garuda init` for every packaged flow.** It proposes only `scout`,
  `planner`, `coder` and `reviewer`, and no opt-in settings, so `research`,
  `dual-review`, `team-build`, `gated-build` and `split-build-review` need
  roles or settings you add yourself.
  [#1173](https://github.com/Darshan2104/Garuda-openagent/issues/1173)
- **Combined requirement verdicts across parallel reviewers.** In
  `dual-review` and `team-build` each reviewer's findings reach the next step
  as text; Garuda does not combine their per-requirement verdicts.
  [#1174](https://github.com/Darshan2104/Garuda-openagent/issues/1174)

Parallel groups (`dual-review`, `team-build`) also cannot run in a checked
flow or from the dashboard (`flow.parallel_verification_unavailable`).

## Next steps

- [Quick start](quickstart.md)
- [Packaged flows](../workflows/starters.md#packaged-flows): pick a flow from
  its diagram
- [FAQs](faq.md)
