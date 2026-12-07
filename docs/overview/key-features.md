# Key features

What Garuda gives you, grouped by the job you are doing. Each section says
what the feature is for and links to the page that shows how to use it. For
every feature with a command to try, see the [Feature index](../reference/features.md).

## Teams of roles and flows

The core of Garuda. A **role** names an exact harness and model (and its
effort, permissions and fallbacks) in `garuda.yaml`. A **flow** chains roles
into steps, passes named outputs (`plan`, `patch`, `review`) between them, and
sends the coder back when the reviewer requests changes, up to `max_rounds`.

- Three packaged flows (`plan-build-review`, `pair`, `plan-only`), plus any
  you define yourself in `garuda.yaml`.
- Mix vendors in one flow: Codex builds, Claude Code reviews.
- Parallel reviewers, consults (one role asks another), and an advisor for a
  second opinion when a run keeps failing.
- Packaged **starters** for common journeys: plan a change, turn feedback
  into a plan, build with an independent review, ask a role.

Read: [Your first flow](../workflows/first-flow.md) ·
[Level 5 · Build a team of roles](../use-cases/teams.md) ·
[Ready-to-use workflows](../use-cases/workflows.md)

## Any harness, any model

- **External harnesses over ACP:** Claude Code, Codex, Cursor, OpenCode, Pi,
  Goose and oh-my-pi, each with your own login, plus custom ACP servers you
  declare. `garuda config check --probe` asks each harness whether it really
  offers the model, effort and mode your role names.
- **Native loop:** any LiteLLM provider with an API key, with retries,
  streaming, reasoning settings, prompt caching and cost accounting.
- Fallback models, runtime routing rules, and skipping a harness whose
  subscription limit is used up.

Read: [Configure models, harnesses and roles](../guides/configuration.md) ·
[External harnesses](../guides/external-harnesses.md)

## Verified, not claimed

The agent saying "done" is a *self-check*. A session is *verified* only by an
**acceptance check** you trust: `--check COMMAND`, a `checks:` entry in your
`garuda.yaml`, or a project check file you trusted. Garuda records a receipt
for each check; a check that changes the code it checks, or depends on test
infrastructure the session itself changed, cannot pass.

Read: [Verification](../guides/sessions-and-flows.md#verification) ·
[Verify the result with your own check](../use-cases/change-code.md#verify-the-result-with-your-own-check)

## Safety and workspaces

- Permission modes (`smart`, `readonly`, `auto`, `yolo`), read-only and
  no-edits runs, and approvals for risky actions that you can answer from
  another terminal or the browser.
- Workspace kinds: `local`, `tmux`, `sandbox` (Bubblewrap or macOS
  Seatbelt), `docker` and `remote` Docker.
- Per-session Git worktrees, merged only after checks pass in Docker.
- Trust prompts before any project-supplied code (hooks, tools, MCP servers,
  checks) runs.

Read: [Safety and workspaces](../guides/safety-and-workspaces.md)

## Sessions you can inspect, resume and hand on

Every run and every flow step is saved with its events, usage, cost and
workspace changes. Resume a session, fork an earlier context, hand a native
session to Claude Code or Codex, run tasks in the background with a queue and
per-runtime capacity, and let Codex and Claude flows that hit a quota limit
continue automatically after the reset.

Read: [Sessions and flows](../guides/sessions-and-flows.md) ·
[Level 4 · Run work in parallel](../use-cases/parallel.md) ·
[Continue quota-stopped flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows)

## Your own agents and project knowledge

Versioned agent definitions that extend the packaged ones, project
instructions, skills, MCP servers, language servers, hooks, your own Python
tools, structured JSON output, and memory notes that only you accept.

Read: [Agent definitions](../harness/agent-definitions.md) ·
[Level 3 · Teach it your project](../use-cases/customize.md)

## A local web dashboard

`garuda web` serves sessions, flows, runs, approvals, usage and provider
limits, setup diagnostics and starters in a browser on your machine, with
chat on the native loop.

Read: [Web dashboard](../guides/web-dashboard.md)

## Automation and evaluation

A headless CLI with stable exit codes, YAML recipes, a Python SDK, and a
JSON-RPC service for scripts, CI and editors. A Harbor adapter and ATIF
trajectory export for benchmarks.

Read: [Level 6 · Automate](../use-cases/automate.md) ·
[Evaluation](../evaluation/index.md)

## Next steps

- [Quick start](quickstart.md)
- [FAQs](faq.md)
- [Feature index](../reference/features.md): every feature with a command to try
