<div class="gd-hero gd-hero--home" markdown>

<p class="gd-eyebrow">Open-source runtime for AI coding agents</p>

# Run one coding agent, or a team of them

Garuda runs AI coding agents on your code. Use its own agent with any model,
or connect the coding agents you already pay for (Claude Code, Codex and
others) and have them plan, build and review as a team. Your own tests decide
whether the work is done.

[Quickstart](overview/quickstart.md){ .md-button .md-button--primary }
[Choose your path](overview/choose-your-path.md){ .md-button }
[Install](guides/getting-started.md){ .md-button }

</div>

## Three ways to use Garuda

Garuda has two parts. The **native harness** is Garuda's own agent: one model
works on your task with Garuda's tools. **Workflows** run several agents as
**roles** (a planner, a coder, a reviewer) in a **flow**. Use either one
alone, or both together.

<div class="grid cards gd-three" markdown>

-   :material-robot: **Native harness**

    ---

    One agent on one task. Garuda calls the model, runs the tools and screens
    every tool call. Needs a provider API key or a local model.

    ```bash
    garuda run -t "…"
    ```

    [:octicons-arrow-right-24: Native harness](harness/index.md)

-   :material-account-group: **Workflows on your subscriptions**

    ---

    A team of agents on Claude Code, Codex and other coding agents, using
    their own logins. <span class="gd-pill gd-pill--brand">No API key</span>

    ```bash
    garuda flow run pair -t "…"
    ```

    [:octicons-arrow-right-24: Workflows](workflows/index.md)

-   :material-vector-combine: **Both together**

    ---

    Garuda's own agent as one role in a team, next to roles on your
    subscriptions. Set `harness: native` on a role, such as a `scout`.

    ```bash
    garuda run --role scout -t "…"
    ```

    [:octicons-arrow-right-24: Harness and workflows together](guides/harness-and-workflows.md)

</div>

`pair` is the smallest packaged flow: a coder and a reviewer. The flow most
pages use adds a planner:
`garuda flow run plan-build-review -t "Add a /health endpoint, with a test"`.

Not sure which fits? [Choose your path](overview/choose-your-path.md) asks
what you already have and gives you the first command.

## Which one do I need?

| You want to… | Use | Start at |
|---|---|---|
| Ask questions about a codebase, or have one agent make a change | Native harness | [Run and chat](harness/run-and-chat.md) |
| Control exactly what an agent may read, write and run | Native harness | [Permissions](harness/permissions.md) |
| Give an agent your project's rules, skills and extra tools | Native harness | [Project instructions](harness/project-instructions.md), [Skills](harness/skills.md), [MCP servers](harness/mcp.md) |
| Use the Claude Code or Codex subscription you already pay for | Workflows | [Use your subscriptions](workflows/subscriptions.md), [Connecting harnesses over ACP](guides/external-harnesses.md) |
| Have one model plan, another build and a third review | Workflows | [Your first flow](workflows/first-flow.md), [Packaged flows](workflows/starters.md#packaged-flows) |
| Write your own flow: your roles, steps, review rounds and checks | Workflows | [Build your own workflow](workflows/build-your-own.md), [Defining a flow](workflows/defining-flows.md) |
| Let a step run for hours and recover from limits and crashes | Workflows | [Long-running steps](workflows/long-running-steps.md), [Recovery](workflows/recovery.md) |
| Run Garuda's own agent as one role inside a team | Both | [Harness and workflows together](guides/harness-and-workflows.md) |
| Call Garuda from Python | SDK | [Python SDK](sdk/index.md) |

## How it fits together

--8<-- "docs/_snippets/fit-together.md"

You give Garuda a task. It goes to one agent on the native harness, or to a
flow whose steps each run as a role.

```mermaid
flowchart TD
  you(["Your task"])
  you -- "garuda run" --> one["Native harness<br/>one agent"]
  you -- "garuda flow run" --> flow["Workflow<br/>plan, build, review"]
  flow -- "approved" --> checks{"Your checks"}
  one -- "saved" --> session[("Sessions")]
  checks -- "saved" --> session
  click one "harness/" "Native harness"
  click flow "workflows/" "Workflows"
  click checks "workflows/checked-flows/" "Checked flows"
  click session "harness/sessions/" "Sessions"
```

In a workflow, the planner writes a plan, the coder turns it into a patch,
and the reviewer approves it or sends it back to the coder. Each flow step
runs as its role, on that role's harness and model. A
**harness** is the program that runs an agent. A role can run on an
**external harness** (Claude Code, Codex and others, driven over the Agent
Client Protocol, ACP, with their own login) or on the **native harness** (with
a provider API key or a local model). Every run and every step is saved as a
session you can inspect, resume or hand on.

| | Native harness | External harness in a workflow |
|---|---|---|
| What runs the agent | Garuda's own agent: it calls the model and runs the tools | Claude Code, Codex and [others](workflows/subscriptions.md#what-each-harness-supports), launched by Garuda |
| Credentials | A provider API key, or a local model | The vendor CLI's own login (your subscription) |
| Who enforces permissions | Garuda, on every tool call | The harness, within the mode Garuda allows |
| Tools, skills, MCP, hooks | Garuda's, configured by you | The harness's own |

## A small example

Three roles on two subscriptions: Claude Code plans and reviews, Codex builds.
Use it when you want a second model to check the first one's work.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  planner:  {harness: claude, model_id: sonnet, permissions: smart, harness_mode: default}
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: auto
    approvals: {allow: ["python -m pytest*"]}   # tests the coder may run
  reviewer: {harness: claude, model_id: opus, permissions: smart, harness_mode: default}
flows:
  build-and-review:
    limits: {silence_min: 30}   # stop a step whose harness is silent for 30 minutes
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

Run a flow in a Git checkout with at least one commit:

```bash
garuda config check --probe
garuda flow run build-and-review -t "Add a /health endpoint that returns status ok, with a test"
```

```text title="What you should see"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "a7760714-…", "state": "completed"}
```

The planner writes a plan, the coder turns it into a patch, and the reviewer
reads both. If the reviewer asks for changes, the coder gets one more round
(`max_rounds: 1`). `garuda config check` prints one `[advice]` line about the
review step (`advice.edit_unchecked`); advice never blocks a run. Verification stays `unavailable` until you add a check you
trust, such as `--check "python -m pytest -q"` (on a flow, checks need Linux).
[Your first flow](workflows/first-flow.md) explains every line.

## Why Garuda

<div class="grid cards" markdown>

-   :material-credit-card-check: **Use what you already pay for**

    ---

    A flow whose roles all run on external harnesses needs no API key. Each
    harness uses its own login.

-   :material-account-switch: **Different models for different jobs**

    ---

    A reviewer on a different model from the coder gives an independent
    second opinion.

-   :material-check-decagram: **"Done" means your tests passed**

    ---

    The agent's own completion claim is a *self-check*. A run is *verified*
    only by a check you stand behind, such as
    `--check "python -m pytest -q"`.

-   :material-history: **Everything is inspectable**

    ---

    Every run and flow step is a session with its events, usage and cost, in
    the CLI or a local web dashboard.

</div>

!!! warning "Safety in one sentence"
    Permission rules and the `sandbox` workspace kind are guardrails, not a
    security boundary: use a [Docker workspace](harness/workspaces.md) for
    code you don't trust.

## What is in the docs

| Section | What it covers |
|---|---|
| [Get started](overview/quickstart.md) | Quickstart, install, [choosing a path](overview/choose-your-path.md), how Garuda works, [every feature on one page](overview/key-features.md) and the [FAQ](overview/faq.md) |
| [Native harness](harness/index.md) | Running one agent: models, modes, permissions, tools, workspaces, `AGENTS.md`, agent definitions, skills, MCP, hooks, memory, sessions |
| [Workflows](workflows/index.md) | Roles, connecting harnesses over ACP, defining flows, prompting, checked flows, long-running steps, recovery, starters |
| [Tutorials](use-cases/index.md) | "I want to… → run this" recipes from easy to advanced |
| [Features](features/index.md) | Web dashboard, scheduled recovery (cron), CI and scripts, recipes, HTTP and ACP servers, routing, usage, benchmarks |
| [SDK](sdk/index.md) | Using the harness and workflows from Python code |
| [Reference](reference/cli.md) | Every command, every `garuda.yaml` key, a cheat sheet and troubleshooting |
| [Internals](how-it-works/index.md) | Short explainers on how each part works inside |

## Community and contributing

Garuda is MIT licensed and developed on
[GitHub](https://github.com/Darshan2104/Garuda-openagent). Report bugs and
ideas as [issues](https://github.com/Darshan2104/Garuda-openagent/issues);
report vulnerabilities as described in
[SECURITY.md](https://github.com/Darshan2104/Garuda-openagent/blob/main/SECURITY.md).
To work on Garuda itself, start with the [Architecture](ARCHITECTURE.md) and
the [Development guide](development/development.md).

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Quickstart**

    ---

    Install Garuda and run your first task in about five minutes.

    [:octicons-arrow-right-24: Quickstart](overview/quickstart.md)

-   :material-sign-direction: **Choose your path**

    ---

    Tell us what you have (an API key, a local model, a subscription) and get
    the first command.

    [:octicons-arrow-right-24: Choose your path](overview/choose-your-path.md)

-   :material-account-group: **Your first flow**

    ---

    Plan, build and review one change with different models.

    [:octicons-arrow-right-24: Your first flow](workflows/first-flow.md)

-   :material-lightbulb-on-outline: **How Garuda works**

    ---

    The one-page mental model: runtime, permissions, workspace, checks and
    sessions.

    [:octicons-arrow-right-24: How Garuda works](guides/how-garuda-works.md)

</div>
