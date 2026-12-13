---
hide:
  - toc
---

# Introduction

> One runtime, two ways to work: a single agent you control closely, or a
> team of agents that plan, build and review, with your own checks deciding
> whether the work is done.

Garuda is an open-source runtime for AI coding agents. It has two main parts.
You can use either one alone, or both together.

<div class="grid cards" markdown>

-   :material-robot: **The harness**

    ---

    Garuda's own agent loop. One model works on your task with Garuda's
    tools, and Garuda screens every tool call. You shape it with
    permissions, modes, skills, MCP servers, hooks and an `AGENTS.md` file.

    `garuda run -t "…"` · `garuda chat`

    [:octicons-arrow-right-24: Harness](harness/index.md)

-   :material-account-group: **Workflows**

    ---

    Several agents on one task. You name **roles** in `garuda.yaml` (a
    planner, a coder, a reviewer), each on a harness such as Claude Code or
    Codex, and chain them into a **flow** with review rounds and checks.

    `garuda flow run NAME -t "…"`

    [:octicons-arrow-right-24: Workflows](workflows/index.md)

</div>

[What Garuda offers](overview/key-features.md){ .md-button .md-button--primary }
[Quick start](overview/quickstart.md){ .md-button }
[How Garuda works](guides/how-garuda-works.md){ .md-button }
[Harness and workflows together](guides/harness-and-workflows.md){ .md-button }

## Which one do I need?

| You want to… | Use | Start at |
|---|---|---|
| Ask questions about a codebase, or have one agent make a change | The harness | [Run and chat](harness/run-and-chat.md) |
| Control exactly what an agent may read, write and run | The harness | [Permissions](harness/permissions.md) |
| Give an agent your project's rules, skills and extra tools | The harness | [Project instructions](harness/project-instructions.md), [Skills](harness/skills.md), [MCP servers](harness/mcp.md) |
| Use the Claude Code or Codex subscription you already pay for | Workflows | [Connecting harnesses over ACP](guides/external-harnesses.md) |
| Have one model plan, another build and a third review | Workflows | [Your first flow](workflows/first-flow.md), [Packaged flows](workflows/starters.md#packaged-flows) |
| Let a step run for hours and recover from limits and crashes | Workflows | [Long-running steps](workflows/long-running-steps.md), [Recovery](workflows/recovery.md) |
| Run Garuda's own agent as one role inside a team | Both | [Harness and workflows together](guides/harness-and-workflows.md) |
| Call Garuda from Python | SDK | [Python SDK](sdk/index.md) |

## How it fits together

```mermaid
flowchart LR
  you(["You: task"]) --> one["Harness<br/>one agent, Garuda's tools"]
  you --> flow{"Workflow<br/>garuda.yaml flow"}
  flow --> plan["plan<br/>planner · model A"]
  plan --> build["build<br/>coder · model B"]
  build --> review["review<br/>reviewer · model C"]
  review -- "changes requested" --> build
  review -- approved --> checks{"Your checks"}
  one --> session[("Sessions,<br/>dashboard")]
  checks --> session
```

Each flow step runs as its role, on that role's harness and model. A role can
run on an external harness (Claude Code, Codex and others, driven over the
Agent Client Protocol with their own login) or on Garuda's own harness (with a
provider API key or a local model). Every run and every step is saved as a
session you can inspect, resume or hand on.

| | Harness (native) | External harness in a workflow |
|---|---|---|
| What runs the agent | Garuda's own model-and-tool loop | Claude Code, Codex, OpenCode and others, launched by Garuda |
| Credentials | A provider API key, or a local model | The vendor CLI's own login (your subscription) |
| Who enforces permissions | Garuda, on every tool call | The harness, within the mode Garuda allows |
| Tools, skills, MCP, hooks | Garuda's, configured by you | The harness's own |

## Why Garuda

- **Use the subscriptions you already pay for.** A flow whose roles all run
  on external harnesses needs no API key.
- **Different models for different jobs.** A reviewer on a different model
  from the coder gives an independent second opinion.
- **"Done" means your tests passed.** The agent's own completion claim is a
  *self-check*. A run is *verified* only by a check you stand behind, such as
  `--check "python -m pytest -q"`.
- **Everything is inspectable.** Every run and flow step is a session with
  its events, usage and cost, in the CLI or a local web dashboard.

## What is in the docs

| Section | What it covers |
|---|---|
| [What Garuda offers](overview/key-features.md) | Every feature on one page, as cards that link to the details, and what is not supported yet |
| [Harness](harness/index.md) | Running one agent: models, modes, permissions, tools, workspaces, `AGENTS.md`, agent definitions, skills, MCP, hooks, memory, sessions |
| [Workflows](workflows/index.md) | Roles, connecting harnesses over ACP, defining flows, prompting, checked flows, long-running steps, recovery, starters |
| [More features](features/index.md) | Web dashboard, scheduled recovery (cron), CI and scripts, recipes, HTTP and ACP servers, routing, usage, benchmarks |
| [SDK](sdk/index.md) | Using the harness and workflows from Python code |
| [Blog](how-it-works/index.md) | Short explainers on how each part works inside |
| [Reference](reference/cli.md) | Every command, every `garuda.yaml` key, a cheat sheet and troubleshooting |
| [Tutorials](use-cases/index.md) | "I want to… → run this" recipes from easy to advanced |

!!! warning "Safety in one sentence"
    Permission rules and the `sandbox` workspace kind are guardrails, not a
    security boundary: use a [Docker workspace](harness/workspaces.md) for
    code you don't trust.

## Community and contributing

Garuda is MIT licensed and developed on
[GitHub](https://github.com/Darshan2104/Garuda-openagent). Report bugs and
ideas as [issues](https://github.com/Darshan2104/Garuda-openagent/issues);
report vulnerabilities as described in
[SECURITY.md](https://github.com/Darshan2104/Garuda-openagent/blob/main/SECURITY.md).
To work on Garuda itself, start with the [Architecture](ARCHITECTURE.md) and
the [Development guide](development/development.md).
