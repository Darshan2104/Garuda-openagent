# FAQs

Short answers to the questions people ask first, each with a link to the page that has the full story.

## Quick example

Most first questions end at one of these two commands. The first runs one
agent on Garuda's own harness; the second runs a planner, a coder and a
reviewer as a team.

```bash
garuda run --mode readonly -t "Explain how this project is organized"
garuda flow run plan-build-review -t "Add a /health endpoint, with a test"
```

## Getting started

### I'm new to Garuda. Where should I start?

1. Do the [Quickstart](quickstart.md): install, pick a path, run one task or
   a plan → build → review flow.
2. Read [Your first flow](../workflows/first-flow.md) to understand roles, steps,
   reviews and verification.
3. Pick recipes from the [Tutorials](../use-cases/index.md), easy to hard.

Not sure which way of using Garuda fits what you have? See
[Choose your path](choose-your-path.md).

### What is Garuda?

An open-source runtime for AI coding agents. You give it a task; it runs one
agent, or a team of agents that plan, build and review, on your code. It
screens what the agents do, records every run as a session, and lets your own
checks decide whether the work is done. See the
[Introduction](../index.md).

### What are the harness and workflows?

Garuda's two parts. The **harness** runs one agent on one task: its model,
tools, permissions, workspace and session (`garuda run`, `garuda chat`).
**Workflows** name roles on Claude Code, Codex or the native harness in
`garuda.yaml` and chain them into flows (`garuda flow run`). See
[Harness and workflows](../guides/harness-and-workflows.md), then the
[Native harness](../harness/index.md) and [Workflows](../workflows/index.md) sections.

A **harness** is the program that runs an agent. The **native harness** is Garuda's own. An **external harness** is another
coding agent, such as Claude Code or Codex, that Garuda launches and drives.

### Do I need an API key?

No, if you use a harness subscription. A role on Claude Code, Codex, Cursor,
OpenCode, Pi, Goose or oh-my-pi uses that tool's own login, and a flow whose
roles all run on harnesses needs no key at all. You need a provider API key,
or a [local model](../harness/models.md#use-a-local-model) configured with
`api_base`, only for Garuda's **native harness**: `garuda chat`, recipes,
`garuda serve` jobs, `--mode eval`/`rigorous`, native runs from the Python SDK
and the dashboard's Chat on a native model, and any role with
`harness: native`. A Claude or ChatGPT subscription login is not an API key,
and the native harness refuses it. See
[Choose how models run](../guides/getting-started.md#2-choose-how-models-run).

### Which subscriptions work?

Any coding agent Garuda ships a harness for, with your own login:

| Coding agent | `harness:` id | Notes |
|---|---|---|
| Claude Code | `claude` | Garuda sets the model, effort and mode, and checks the login |
| Codex | `codex` | Garuda sets the model, effort and mode, and checks the login |
| OpenCode | `opencode` | Uses the model from its own configuration; needs `permissions: auto` or `yolo` |
| Cursor Agent | `cursor` | Uses the model from its own configuration |
| Pi | `pi` | Uses the model from its own configuration |
| Goose | `goose` | Uses the model from its own configuration |
| oh-my-pi | `omp` | Only a launch check was run; see the [conformance report](../development/omp-acp-conformance.md) |

Claude Code and Codex are the most complete. Install and login steps for each
are in [Vendor setup](../guides/external-harnesses.md#vendor-setup).

### Can I use a local model?

Yes. Point a model alias at any server that speaks the OpenAI
chat-completions API and supports tool calls (`mlx_lm.server`, llama.cpp, LM
Studio, vLLM). It needs no account and no key, and it runs on the native
harness. See [Use a local model](../harness/models.md#use-a-local-model).

### Which models can I use?

On a harness, any model that harness offers to your account: `model_id` is
that harness's exact id (for Claude Code: `haiku`, `sonnet`, `opus`, or a full
id). `garuda config check --probe` asks the harness whether it really offers
the model, effort and mode a role names. On the native harness, any
[LiteLLM provider](https://docs.litellm.ai/docs/providers) model, chosen with
`--model provider/model` or `GARUDA_MODEL`.

### Which operating systems are supported?

macOS and Linux, with Python 3.12+. Native Windows is not supported; use WSL 2.
A few features need Linux: acceptance checks on a flow (`flow run --check`)
and starting flows, background runs or worktrees from the dashboard. On
macOS, the dashboard offers the equivalent command to copy instead.

### What does it cost?

Garuda is free and MIT licensed. Model calls use your harness subscription's
quota or your provider's per-token pricing. Sessions record reported usage and
cost; `garuda web` shows them by model and provider.

### How do I update Garuda?

With the tool that installed it: `uv tool upgrade garuda-openagent` or
`pipx upgrade garuda-openagent`. In a checkout, pull the latest code.
`garuda --version` prints the version you have. See
[Install](../guides/getting-started.md#1-install).

## Roles, flows and agents

### How do I define my own workflow?

In `garuda.yaml`. Name **roles** (a harness and an exact model each), then
list the **steps** of a **flow**: which role runs each step, what it hands to
the next, and who reviews it.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  planner:  {harness: claude, model_id: sonnet, permissions: smart, harness_mode: default}
  coder:    {harness: codex, model_id: gpt-6.2-sol, permissions: auto}
  reviewer: {harness: claude, model_id: opus, permissions: smart, harness_mode: default}
flows:
  build-and-review:
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

Check it with `garuda config check --probe`, then run it with
`garuda flow run build-and-review -t "…"`. See
[Build your own workflow](../workflows/build-your-own.md) and
[Defining a flow](../workflows/defining-flows.md). Garuda also ships
[packaged flows](../workflows/starters.md#packaged-flows) you can run as they
are.

Rather not write the file? `garuda flow new "…"` drafts a flow from a plain
description, checks it and adds it after your yes: [Create a flow from a
description](../workflows/describe-a-flow.md).

Rather not decide the steps? In a **dynamic workflow** you list the agents and a
lead agent decides who does what: [Build a dynamic workflow](../use-cases/dynamic-workflow.md).

### What is the difference between a role, an agent definition and a profile?

- A **role** is a named harness + exact model (+ effort, permissions,
  fallbacks) in `garuda.yaml`. Flows are built from roles.
- An **agent definition** is a versioned file that describes an agent's
  prompt, tools and permissions, created and inspected with `garuda agent …`.
- A **profile** (`build`, `plan`, `explore`, `reviewer`, …) is the native
  harness's bundle of tools, permission rules and prompt, chosen with `--agent`.

See [How Garuda works](../guides/how-garuda-works.md) and
[Agent definitions](../harness/agent-definitions.md).

### Can one flow use Claude Code and Codex together?

Yes. Each step runs as its own role, so the coder can be on Codex and the
reviewer on Claude Code. The [Codex and Claude worked
example](../use-cases/codex-and-claude.md) runs every packaged workflow that way.

### Why should the reviewer use a different model from the coder?

So the review is a second opinion rather than the same model agreeing with
itself. A review is still not verification: only your acceptance checks
decide whether the work is verified.

### What does "checked flow" mean, and where does it run?

A checked flow is a flow with at least one acceptance check: a command you
trust, such as your test suite, given with `--check` or listed under `checks:`
in `garuda.yaml`. After the last step Garuda runs the checks on the final
workspace, and the flow is *verified* only when they pass.

```bash
garuda flow run plan-build-review -t "Add a /health endpoint, with a test" --check "python -m pytest -q"
```

Checked flows run on **Linux** only, where Garuda runs each step in its own
supervised worker. On macOS, `flow run` with a check refuses with
`flow.verification_unavailable` before any step starts: run the flow without
checks and run your tests yourself. A check on a single `garuda run` is
separate; see [Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks).
More in [Checked flows](../workflows/checked-flows.md).

### A flow stopped on a usage limit. Do I lose the work?

No. Finished steps are kept, and after the reset `garuda flow resume FLOW_ID`
runs the stopped step again from the workspace as it was left. With quota
recovery enabled, Codex and Claude flows continue by themselves; see
[Resume after an interruption or usage
limit](../workflows/recovery.md#what-to-do-when-a-flow-stops)
and [Continue quota-stopped
flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows).

## Safety and data

### It edited files without asking. Is that safe?

It did what its permission mode allowed. `smart` lets the agent edit files in
the workspace and asks before riskier actions. In a headless run nobody can
answer, so the ask is denied and recorded. A background flow step started
from the dashboard parks it instead, until you answer it or it times out
([Who answers "ask"](../harness/permissions.md#who-answers-ask)). `auto` and `yolo`
allow everything. Run in a Git repository so `git diff` shows every change,
use `--mode readonly` or `--no-edits` to inspect without editing, and use a
Docker workspace for anything untrusted.

!!! warning "Guardrails are not a sandbox"
    Permission rules and the `sandbox` workspace kind reduce risk. Neither is
    a full boundary: permission rules are guardrails, and on macOS the sandbox
    does not stop the agent from reading host files. Docker (local or remote) is the
    documented boundary for untrusted code. See
    [Workspaces and sandboxes](../harness/workspaces.md).

### What data leaves my machine?

The task text and whatever the agent reads (file contents, command output) go
to the model provider or harness vendor you chose. Garuda never reads or
copies your harness logins; it launches the vendor's adapter, which uses
them. OpenTelemetry export is off: it runs only in a Python program that installs it
and turns it on.

### Is my code sent anywhere?

Only to the model you chose. Garuda is not a hosted service: it runs on your
machine, and what the agent reads from your code goes to that model's
provider or harness vendor as part of the conversation. With a local model
server, model calls go to that server. The native harness's web tools
(`web_fetch`, `web_search`) contact the sites and search service they are
asked for. Don't start a run in a directory that holds secrets you don't want
to share with the provider.

### Do I need Docker?

Not to start. Garuda runs agents in your checkout by default. Docker is for
two things: a [Docker workspace](../harness/workspaces.md) when you run code
you don't trust, and enforced
[read-only roles](../workflows/roles.md#read-only-roles-run-in-docker) on an
external harness. Without Docker, `garuda init` proposes planner and reviewer
roles that are read-only by a guardrail instead.

### Where are my sessions stored?

Under `~/.agent/sessions/<id>/`, or wherever `GARUDA_SESSIONS_DIR` points.
`garuda sessions` lists them and `garuda sessions show latest` prints one.
See [Sessions](../harness/sessions.md).
Your configuration lives in `~/.agent/settings.yaml` and `~/.agent/garuda.yaml`
(user) and the project's `.agent/` directory
([Where settings live](../harness/index.md#where-settings-live)).

## Help

### Something isn't working. What do I check?

1. `garuda doctor` checks configuration, harness logins, leases and worktrees.
2. `garuda runtime inspect claude` (or your harness id) shows whether the
   harness is installed and logged in.
3. `garuda config check --probe` validates `garuda.yaml` against each harness.
4. `garuda sessions show latest` or `garuda flow show latest` shows the error
   code; look it up in [Troubleshooting](../reference/troubleshooting.md).

If that doesn't help, open an
[issue](https://github.com/Darshan2104/Garuda-openagent/issues) with the
error code and the output of `garuda doctor`.

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Quickstart**

    ---

    Install Garuda and run your first task in about five minutes.

    [:octicons-arrow-right-24: Quickstart](quickstart.md)

-   :material-sign-direction: **Choose your path**

    ---

    Match what you already have to the first command to run.

    [:octicons-arrow-right-24: Choose your path](choose-your-path.md)

-   :material-lifebuoy: **Troubleshooting**

    ---

    Every error code, what it means and what to do.

    [:octicons-arrow-right-24: Troubleshooting](../reference/troubleshooting.md)

</div>
