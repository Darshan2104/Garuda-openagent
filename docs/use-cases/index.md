# Tutorials

Short, copy-paste recipes for running Garuda, from three worked examples you can follow end to end to seven levels ordered from easy to hard.

Each recipe says when to use it, gives the command, explains what happens and
lists what to watch for. New to Garuda? Do the
[Quickstart](../overview/quickstart.md) first; full install detail is in
[Install](../guides/getting-started.md).

## Pick by what you want to do

### Worked examples

Follow one of these from start to finish. They run on the Claude Code and
Codex subscriptions you already have, with no provider API key.

<div class="grid cards" markdown>

-   :material-package-variant-closed: **Ready-to-use workflows**

    ---

    <span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">About 15 minutes</span>

    Plan a change, then build and review it, with five packaged starters on a
    small example project. No flow to write.

    [:octicons-arrow-right-24: Run a starter](workflows.md)

-   :material-account-switch: **Codex and Claude together**

    ---

    <span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">Docker</span> <span class="gd-pill">About 45 minutes</span>

    One `garuda.yaml` with seven roles and three flows of your own: one vendor
    plans or builds, the other reviews and can send the work back.

    [:octicons-arrow-right-24: Follow the worked example](codex-and-claude.md)

-   :material-account-network: **Build a dynamic workflow**

    ---

    <span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">About 15 minutes</span>

    Write a small team, let a lead agent split a task between a coder, a tester
    and a writer, then add a reviewer.

    [:octicons-arrow-right-24: Build the team](dynamic-workflow.md)

</div>

### Step by step, in seven levels

Each level builds on the one before. The times are rough guides for reading
the level and trying its first recipes.

<div class="grid cards" markdown>

-   <span class="gd-level">Level 1</span> **Explore safely**

    ---

    <span class="gd-pill">About 10 minutes</span>

    Ask questions about a codebase and get a review or a plan, without
    changing a file.

    [:octicons-arrow-right-24: Open Level 1](explore.md)

-   <span class="gd-level">Level 2</span> **Change code**

    ---

    <span class="gd-pill">About 20 minutes</span>

    Fix a bug with Git as a safety net, approve risky actions yourself, and
    count a run done only when your tests pass.

    [:octicons-arrow-right-24: Open Level 2](change-code.md)

-   <span class="gd-level">Level 3</span> **Teach it your project**

    ---

    <span class="gd-pill">About 20 minutes</span>

    Give standing instructions, make your own agent, add skills, MCP tools,
    hooks and Python tools.

    [:octicons-arrow-right-24: Open Level 3](customize.md)

-   <span class="gd-level">Level 4</span> **Run work in parallel**

    ---

    <span class="gd-pill">About 15 minutes</span>

    Run tasks in the background, let two tasks edit at once in separate
    worktrees, and merge only when checks pass.

    [:octicons-arrow-right-24: Open Level 4](parallel.md)

-   <span class="gd-level">Level 5</span> **Build a team of roles**

    ---

    <span class="gd-pill gd-pill--brand">No API key</span> <span class="gd-pill">About 30 minutes</span>

    Set up roles, run plan → build → review flows and write your own flow.
    The main path for subscription users.

    [:octicons-arrow-right-24: Open Level 5](teams.md)

-   <span class="gd-level">Level 6</span> **Automate**

    ---

    <span class="gd-pill">About 20 minutes</span>

    Run Garuda from scripts, CI, Python and HTTP, and let flows continue
    after a usage limit resets.

    [:octicons-arrow-right-24: Open Level 6](automate.md)

-   <span class="gd-level">Level 7</span> **Advanced**

    ---

    <span class="gd-pill">About 20 minutes</span>

    Run single tasks on Claude Code, Codex and other harnesses, hand sessions
    over, and route tasks by rule.

    [:octicons-arrow-right-24: Open Level 7](advanced.md)

</div>

## I want to… → go to

The most common tasks, with the command each recipe is built around.

| I want to… | Go to | Command |
|---|---|---|
| Understand a codebase without changing it | [Level 1](explore.md#ask-questions-about-a-codebase) | `garuda run --mode readonly -t "…"` |
| Fix a failing test | [Level 2](change-code.md#fix-a-bug-with-a-git-safety-net) | `garuda run -t "…"` |
| Count a run done only if my tests pass | [Level 2](change-code.md#verify-the-result-with-your-own-check) | `garuda run --check "python -m pytest -q" -t "…"` |
| Use my Claude Code or Codex subscription | [Level 5](teams.md#set-up-your-roles) | `garuda init`, then `garuda run --role coder -t "…"` |
| Plan, build and review one change | [Level 5](teams.md#run-a-plan-build-review-flow) | `garuda flow run plan-build-review -t "…"` |
| Try a packaged workflow on an example project | [Ready-to-use workflows](workflows.md) | `garuda starter list` |
| Have one vendor build and the other review | [Codex and Claude together](codex-and-claude.md#4-custom-flows-codex-and-claude-working-together) | `garuda flow run scout-fix-review -t "…"` |
| Write my own flow | [Level 5](teams.md#write-your-own-flow) | `garuda config show --flow plan-build-review` |
| Let a lead agent split a task between several agents | [Build a dynamic workflow](dynamic-workflow.md) | `garuda flow run orchestrate -t "…"` |
| Run Garuda in CI | [Level 6](automate.md#use-garuda-in-scripts-and-ci) | `garuda run --json -t "…"` |
| Watch runs, flows and approvals in a browser | [Level 4](parallel.md#watch-it-all-in-the-dashboard) | `garuda web` |

## Start here: roles and flows (subscription users)

If you have a Claude Code or Codex subscription and no provider API key, this
is your main path. Everything on it runs your logged-in harnesses through
roles and flows.

<div class="gd-steps" markdown>

1.  **Set up roles**

    Name each job's harness and exact model:
    [Level 5 · Set up your roles](teams.md#set-up-your-roles), or follow
    [Your first flow](../workflows/first-flow.md) step by step.

    ```bash
    garuda init --flows plan-build-review --model claude=sonnet --model claude=opus
    garuda doctor
    ```

    The two `--model` options put the coder on Sonnet and the reviewer on
    Opus. A flow refuses a reviewer that runs on the same harness and model
    as the coder (`flow.review_not_independent`), and a plain `garuda init`
    leaves every role on the harness's default model.

    Only have Codex? Use the Codex tab of
    [Your first flow](../workflows/first-flow.md#run-it) instead.

2.  **Run a packaged workflow**

    Plan, build and review with [Ready-to-use workflows](workflows.md), or
    run the packaged flow directly.

    ```bash
    garuda starter list
    garuda flow run plan-build-review -t "Add a /health endpoint that returns 200 and a test for it"
    ```

3.  **See it end to end**

    The [Codex and Claude worked example](codex-and-claude.md) runs every
    packaged starter and three custom cross-vendor flows.

4.  **Define your own flow**

    [Write your own flow](teams.md#write-your-own-flow) in `garuda.yaml`.

</div>

!!! note "Native harness or subscription harness"
    A plain `garuda run`, `garuda chat`, `--agent`, `--mode` and recipes run
    on Garuda's native harness, which calls a model with a provider API key. Most of Levels 1 to 3 use it. With only a Claude Code or
    Codex subscription, run tasks as [roles](teams.md#run-a-task-as-a-role)
    or with `--runtime claude`, and use flows ([Level 5](teams.md),
    [worked example](codex-and-claude.md)). Each recipe says which it needs.

## All levels

Every recipe, level by level. Each level also links to the feature pages that
explain the same features in full, in the
[Native harness](../harness/index.md), [Workflows](../workflows/index.md),
[Features](../features/index.md) and [SDK](../sdk/index.md) tabs.

## Ready-to-use workflows

[Garuda Starters](workflows.md) package five common journeys (ask a role, plan
a change, plan from feedback, build and review, run with a role) on top of the
roles and flows you configure, with readiness, a command preview and explicit
next actions. Try them on the bundled reconnect example project. The
[worked example](codex-and-claude.md) runs them all on Codex and Claude Code
subscription logins. For custom prompt sequences on the native harness, use
[recipes](automate.md#run-a-multi-step-recipe).

## Level 1 · Explore safely

Read-only recipes. [Open Level 1 →](explore.md)
Feature pages: [Permissions](../harness/permissions.md), [Modes](../harness/modes.md), [Tools](../harness/tools.md), [Subagents](../harness/subagents.md), [Sessions](../harness/sessions.md).

| I want to… | Run |
|---|---|
| [Understand a codebase](explore.md#ask-questions-about-a-codebase) | `garuda run --mode readonly -t "…"` |
| [Be sure nothing changed](explore.md#make-sure-a-run-changes-nothing) | `garuda run --no-edits -t "…"` |
| [Get a review of my changes](explore.md#review-your-uncommitted-changes) | `garuda run --agent reviewer --mode readonly -t "…"` |
| [Plan a change first](explore.md#plan-a-change-before-making-it) | `garuda run --agent plan -t "…"` |
| [Ask a follow-up](explore.md#ask-a-follow-up-question) | `garuda run --mode readonly --resume latest -t "…"` |
| [Read PDFs and spreadsheets](explore.md#read-pdfs-and-spreadsheets) | `garuda run --mode readonly -t "Summarize report.pdf"` |
| [Browse past runs](explore.md#browse-past-runs-in-the-dashboard) | `garuda web --read-only` |

## Level 2 · Change code

Garuda edits files and runs commands. [Open Level 2 →](change-code.md)
Feature pages: [Run and chat](../harness/run-and-chat.md), [Budgets and checks](../harness/budgets-and-checks.md), [Workspaces and sandboxes](../harness/workspaces.md), [Models](../harness/models.md), [Sessions](../harness/sessions.md).

| I want to… | Run |
|---|---|
| [Fix a bug, with Git as a safety net](change-code.md#fix-a-bug-with-a-git-safety-net) | `garuda run -t "…"` |
| [Approve risky actions myself](change-code.md#chat-and-approve-risky-actions-yourself) | `garuda chat` |
| [Work in a browser](change-code.md#work-with-the-agent-in-your-browser) | `garuda web --allow-workspace .` |
| [Count it done only if my tests pass](change-code.md#verify-the-result-with-your-own-check) | `garuda run --check "python -m pytest -q" -t "…"` |
| [Have the agent gather evidence](change-code.md#make-garuda-prove-the-fix) | `garuda run --mode rigorous -t "…"` |
| [Run untrusted code](change-code.md#run-untrusted-code-in-docker) | `garuda run --workspace-kind docker --no-network -t "…"` |
| [Limit writes and network](change-code.md#limit-writes-and-network-with-the-os-sandbox) | `garuda run --workspace-kind sandbox -t "…"` |
| [Cap time and turns](change-code.md#cap-time-turns-and-cost) | `garuda run --deadline-sec 900 --max-turns 30 -t "…"` |
| [Refuse edits to files that changed](change-code.md#refuse-edits-to-files-that-changed-since-they-were-read) | `edit: {contract: versioned}` in an agent |
| [Reuse what an earlier run did](change-code.md#name-a-session-and-build-on-it) | `garuda run -t "… @fix-tests …"` |
| [Try another model](change-code.md#use-a-different-model-for-one-run) | `garuda run --model provider/model -t "…"` |

## Level 3 · Teach it your project

Project files that shape every run. [Open Level 3 →](customize.md)
Feature pages: [Project instructions](../harness/project-instructions.md), [Agent definitions](../harness/agent-definitions.md), [Memory](../harness/memory.md), [Skills](../harness/skills.md), [MCP](../harness/mcp.md), [Hooks](../harness/hooks.md), [Python tools](../harness/python-tools.md).

| I want to… | Add |
|---|---|
| [Give standing instructions](customize.md#give-garuda-project-instructions) | `AGENTS.md` at the project root |
| [Make my own agent](customize.md#create-your-own-agent) | `garuda agent new <name> --from garuda/build` |
| [See what an agent will do](customize.md#see-exactly-what-an-agent-will-do) | `garuda agent show <name>` |
| [Get JSON back](customize.md#get-structured-json-back) | `output.schema` in the agent |
| [Let it propose notes to remember](customize.md#let-the-agent-propose-notes-to-remember) | `garuda memory review` |
| [Teach a repeatable procedure](customize.md#add-a-skill) | `.agent/skills/<name>/SKILL.md` |
| [Use tools from an MCP server](customize.md#connect-mcp-tools) | `.agent/mcp.json`, then `garuda mcp trust` |
| [Block or log tool calls](customize.md#block-or-log-tool-calls-with-a-hook) | `hooks:` in `~/.agent/settings.yaml` |
| [Write my own tool in Python](customize.md#add-your-own-python-tools) | `.agent/tools/<name>.py` |

## Level 4 · Run work in parallel

Background runs, separate worktrees, and checked merges.
[Open Level 4 →](parallel.md)
Feature pages: [Sessions](../harness/sessions.md), [Git worktrees](../harness/workspaces.md#git-worktrees), [Usage and limits](../features/usage-and-limits.md), [Web dashboard](../guides/web-dashboard.md).

| I want to… | Run |
|---|---|
| [Get my terminal back](parallel.md#run-a-task-in-the-background) | `garuda run --bg -t "…"` |
| [Let two tasks edit at once](parallel.md#let-two-tasks-edit-at-once) | `garuda run --isolation worktree -t "…"` |
| [Merge only if checks pass](parallel.md#check-and-merge-a-worktree-session) | `garuda sessions merge <name> --check "…"` |
| [Answer an approval from elsewhere](parallel.md#answer-an-approval-from-another-terminal-or-the-browser) | `garuda approvals answer <session> <id> --allow` |
| [See who owns a stuck session](parallel.md#see-who-owns-a-session-and-whether-it-can-be-recovered) | `garuda sessions show <name> --json` |
| [Cap runs per runtime](parallel.md#limit-how-many-runs-happen-at-once) | `capacity:` in `~/.agent/settings.yaml` |
| [Watch everything](parallel.md#watch-it-all-in-the-dashboard) | `garuda web` |
| [See usage, cost and limits](parallel.md#see-usage-cost-and-limits) | `garuda web --read-only` → Usage |

## Level 5 · Build a team of roles

Roles, flows, reviews, consults, and project checks.
[Open Level 5 →](teams.md)
Feature pages: [Roles](../workflows/roles.md), [Defining flows](../workflows/defining-flows.md), [Checked flows](../workflows/checked-flows.md), [Long-running steps](../workflows/long-running-steps.md), [Recovery](../workflows/recovery.md).

| I want to… | Run |
|---|---|
| [Set up roles](teams.md#set-up-your-roles) | `garuda init`, `garuda doctor` |
| [Run as a role](teams.md#run-a-task-as-a-role) | `garuda run --role coder -t "…"` |
| [Plan, build and review in one go](teams.md#run-a-plan-build-review-flow) | `garuda flow run plan-build-review -t "…"` |
| [Verify a whole flow](teams.md#run-a-plan-build-review-flow) | `garuda flow run plan-build-review -t "…" --check "python -m pytest -q"` |
| [Write my own flow](teams.md#write-your-own-flow) | `garuda config show --flow <name>` |
| [Let a lead split the work between agents](dynamic-workflow.md) | `orchestrate:` on a flow step |
| [Let one step work for hours](teams.md#let-one-step-work-for-hours) | `long_run:` on a flow step |
| [Undo a flow step's edits](codex-and-claude.md#7-inspect-and-recover) | `garuda flow rollback <flow> --to N` |
| [Let one role ask another](teams.md#let-one-role-ask-another) | `consult: [planner]` on a role |
| [Require checks in this project](teams.md#require-checks-for-every-run-in-this-project) | `garuda config trust` |
| [Keep a role from changing anything](teams.md#keep-a-role-from-changing-anything) | `write_policy: no-edits` |

## Level 6 · Automate

Run Garuda from files, scripts, and programs. [Open Level 6 →](automate.md)
Feature pages: [Recipes](../features/recipes.md), [CI and scripts](../features/ci-and-scripts.md), [SDK](../sdk/index.md), [HTTP and ACP server](../features/http-and-acp-server.md), [Scheduled recovery](../features/scheduled-recovery.md).

| I want to… | Use |
|---|---|
| [Chain steps (plan → build → test)](automate.md#run-a-multi-step-recipe) | `garuda recipe run fix-and-test.yaml` |
| [Run in a script or CI job](automate.md#use-garuda-in-scripts-and-ci) | `garuda run --json -t "…"` |
| [Start many and poll them](automate.md#use-garuda-in-scripts-and-ci) | `garuda run --bg`, `garuda sessions show SESSION --json` |
| [Embed in a Python program](automate.md#call-garuda-from-python) | `SoftwareAgent` |
| [Submit jobs over HTTP](automate.md#call-garuda-over-http) | `garuda serve` |
| [Continue flows after a usage limit](automate.md#continue-quota-stopped-codex-and-claude-flows) | `garuda recovery enable` |

## Level 7 · Advanced

External harnesses, handoffs, routing, and a second model.
[Open Level 7 →](advanced.md)
Feature pages: [External harnesses](../guides/external-harnesses.md), [Routing and handoff](../features/routing-and-handoff.md), [Subagents](../harness/subagents.md#a-cheaper-model-for-investigation), [Evaluation](../evaluation/index.md).

| I want to… | Run |
|---|---|
| [See which harnesses are ready](advanced.md#see-which-external-harnesses-are-ready) | `garuda runtime list` |
| [Use Claude Code, Codex, …](advanced.md#run-a-task-with-claude-code-codex-or-another-harness) | `garuda run --runtime claude -t "…"` |
| [Hand a session to a harness](advanced.md#hand-off-a-garuda-session-to-an-external-harness) | `garuda runtime handoff --session latest --to codex` |
| [Recover after an interruption](advanced.md#recover-or-take-back-a-session) | `garuda runtime recover --session latest` |
| [Continue on another runtime](advanced.md#recover-or-take-back-a-session) | `garuda run --resume latest --as claude -t "…"` |
| [Skip a harness that hit its limit](advanced.md#skip-a-harness-whose-subscription-limit-is-used-up) | a role `fallback` |
| [Choose the runtime automatically](advanced.md#route-tasks-to-runtimes-automatically) | `routing:` in `~/.agent/settings.yaml` |
| [Add a cheaper investigation model](advanced.md#add-a-cheaper-model-for-investigation) | `collection:` in `~/.agent/settings.yaml` |
| [Benchmark and evaluate](advanced.md#benchmark-and-evaluate) | `garuda run --mode eval --trajectory run.jsonl -t "…"` |

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    Define roles and run a plan → build → review flow, line by line.

    [:octicons-arrow-right-24: Start](../workflows/first-flow.md)

-   :material-package-variant-closed: **Ready-to-use workflows**

    ---

    The five packaged starters, on an example project.

    [:octicons-arrow-right-24: Run a starter](workflows.md)

-   :material-format-list-bulleted: **Cheat sheet**

    ---

    Every command on one page.

    [:octicons-arrow-right-24: Open](../reference/cheat-sheet.md)

</div>
