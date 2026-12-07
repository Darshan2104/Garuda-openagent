# FAQs

Short answers to the questions people ask first, with a link to the page that
has the full story.

## Getting started

### I'm new to Garuda. Where should I start?

1. Do the [Quick start](quickstart.md): install, connect one harness or API
   key, run one task, then a plan → build → review flow.
2. Read [Your first flow](../workflows/first-flow.md) to understand roles, steps,
   reviews and verification.
3. Pick recipes from the [Tutorials](../use-cases/index.md), easy to hard.

### What are the harness and workflows?

Garuda's two parts. The **harness** runs one agent on one task: its model,
tools, permissions, workspace and session (`garuda run`, `garuda chat`).
**Workflows** name roles on Claude Code, Codex or the native harness in
`garuda.yaml` and chain them into flows (`garuda flow run`). See
[Harness and workflows](../guides/harness-and-workflows.md), then the
[Harness](../harness/index.md) and [Workflows](../workflows/index.md) sections.

### Do I need an API key?

No, if you use a harness subscription. A role on Claude Code, Codex, Cursor,
OpenCode, Pi, Goose or oh-my-pi uses that tool's own login, and a flow whose
roles all run on harnesses needs no key at all. You need a provider API key,
or a [local model](../harness/models.md#use-a-local-model) configured with
`api_base`, only for Garuda's **native loop**: `garuda chat`, recipes, the Python SDK,
`garuda serve` jobs, dashboard chat, `--mode eval`/`rigorous`, and any role
with `harness: native`. A Claude or ChatGPT subscription login is not an API
key, and the native loop refuses it. See
[Choose how models run](../guides/getting-started.md#2-choose-how-models-run).

### Which models can I use?

On a harness, any model that harness offers to your account: `model_id` is
that harness's exact id (for Claude Code: `haiku`, `sonnet`, `opus`, or a full
id). `garuda config check --probe` asks the harness whether it really offers
the model, effort and mode a role names. On the native loop, any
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

## Roles, flows and agents

### What is the difference between a role, an agent definition and a profile?

- A **role** is a named harness + exact model (+ effort, permissions,
  fallbacks) in `garuda.yaml`. Flows are built from roles.
- An **agent definition** is a versioned file that describes an agent's
  prompt, tools and permissions, created and inspected with `garuda agent …`.
- A **profile** (`build`, `plan`, `explore`, `reviewer`, …) is the native
  loop's bundle of tools, permission rules and prompt, chosen with `--agent`.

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
them. OpenTelemetry export is optional and off unless you install and enable
it.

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
