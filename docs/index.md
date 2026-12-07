---
hide:
  - toc
---

# Introduction

> Configure the models you already use, then run them as a team: one plans,
> one builds, one reviews, and your own checks decide whether the work is done.

Garuda is an open-source runtime for multi-agent coding workflows. You name
**roles** in one `garuda.yaml` file (a planner on one model, a coder on
another, an independent reviewer on a third), each pinned to an exact
**harness** such as Claude Code or Codex and an exact model. Garuda runs them
as a **flow** (plan → build → review, with review rounds), screens what they
may do, keeps the work in a workspace you choose, verifies the result with
checks you trust, and records every step in a **session** you can inspect,
resume or hand on.

[Quick start](overview/quickstart.md){ .md-button .md-button--primary }
[Key features](overview/key-features.md){ .md-button }
[FAQs](overview/faq.md){ .md-button }

## Why Garuda

- **Use the subscriptions you already pay for.** Claude Code, Codex, Cursor,
  OpenCode, Pi, Goose and oh-my-pi are driven through the Agent Client
  Protocol (ACP) with your own login. No API key is needed for a flow whose
  roles all run on a harness.
- **Different models for different jobs.** A reviewer on a different model
  from the coder gives an independent second opinion; a cheaper model can
  scout while a stronger one plans.
- **"Done" means your tests passed.** The agent's own completion claim is
  recorded as a *self-check*. A run is *verified* only by an acceptance check
  you stand behind, such as `--check "python -m pytest -q"`.
- **Everything is inspectable.** Every run and every flow step is saved as a
  session with its events, usage and cost, viewable from the CLI or a local
  web dashboard.

## How it fits together

```mermaid
flowchart LR
  you(["You: task + garuda.yaml"]) --> flow{"Flow"}
  flow --> plan["plan<br/>planner · model A"]
  plan --> build["build<br/>coder · model B"]
  build --> review["review<br/>reviewer · model C"]
  review -- "changes requested" --> build
  review -- approved --> checks{"Your acceptance<br/>checks"}
  checks --> session[("Sessions,<br/>dashboard")]
```

Each step runs as its role on that role's harness and model, in your checkout
or an isolated Git worktree or Docker container. A single task works the same
way without a flow: `garuda run --role coder -t "…"`.

## Two ways a role can run

| | External harness | Native loop |
|---|---|---|
| What runs the agent | Claude Code, Codex, OpenCode, … launched by Garuda over ACP | Garuda's own model-and-tool loop |
| Credentials | The vendor CLI's own login (your subscription) | A provider API key (OpenRouter, Anthropic, OpenAI, any LiteLLM provider) |
| Who enforces permissions | The harness, within the mode Garuda allows | Garuda, on every tool call |
| Typical use | Roles and flows | `garuda chat`, recipes, the Python SDK, eval runs |

A flow can mix both step by step. [How Garuda works](guides/how-garuda-works.md)
explains runtimes, workspaces, permissions and sessions in one page.

## Where to start

<div class="grid cards" markdown>

-   :material-rocket-launch: **Quick start**

    ---

    Install, connect Claude Code (or Codex, or an API key), run one task,
    then a plan → build → review flow.

    [:octicons-arrow-right-24: Quick start](overview/quickstart.md)

-   :material-account-group: **Your first flow**

    ---

    Define a planner, coder and reviewer on the models you choose, and read,
    resume and verify the flow.

    [:octicons-arrow-right-24: First flow](workflows/first-flow.md)

-   :material-stairs: **Use cases**

    ---

    "I want to… → run this" recipes from reading code safely to teams of
    roles and automation.

    [:octicons-arrow-right-24: Use cases](use-cases/index.md)

-   :material-folder-play: **Runnable examples**

    ---

    Copy-paste configs with expected output: one agent on Claude Code,
    plan → build → review, review loops, parallel reviewers, mixed harnesses.

    [:octicons-arrow-right-24: Examples](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)

</div>

## What is in the box

| Component | What it is for | Read |
|---|---|---|
| `garuda.yaml` roles and flows | Name each role's harness and model; chain roles into flows | [Configure models, harnesses and roles](guides/configuration.md) |
| Agent definitions | Versioned agents that extend the packaged ones | [Agent definitions](harness/agent-definitions.md) |
| Sessions and flows | Records, resume, handoff, background runs, verification | [Sessions and flows](guides/sessions-and-flows.md) |
| Workspaces and permissions | Local, sandbox, Docker or remote execution; permission modes | [Safety and workspaces](guides/safety-and-workspaces.md) |
| Web dashboard | Sessions, flows, approvals, usage and setup diagnostics in a browser | [Web dashboard](guides/web-dashboard.md) |
| Packaged starters | Ready-to-run planning, feedback, build-and-review journeys | [Ready-to-use workflows](use-cases/workflows.md) |
| CLI, SDK, JSON-RPC service | Every way to drive Garuda | [CLI reference](reference/cli.md), [Level 6 · Automate](use-cases/automate.md) |
| Evaluation | Harbor benchmark adapter, trajectories, offline evidence | [Evaluation](evaluation/index.md) |

!!! warning "Safety in one sentence"
    Permission rules and the `sandbox` workspace kind are guardrails, not a
    security boundary: use a [Docker workspace](guides/safety-and-workspaces.md)
    for code you don't trust.

## Community and contributing

Garuda is MIT licensed and developed on
[GitHub](https://github.com/Darshan2104/Garuda-openagent). Report bugs and
ideas as [issues](https://github.com/Darshan2104/Garuda-openagent/issues);
report vulnerabilities as described in
[SECURITY.md](https://github.com/Darshan2104/Garuda-openagent/blob/main/SECURITY.md).
To work on Garuda itself, start with the [Architecture](ARCHITECTURE.md) and
the [Development guide](development/development.md).
