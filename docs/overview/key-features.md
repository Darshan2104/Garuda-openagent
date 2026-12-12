# Key features

Garuda has two parts. The **harness** runs one agent on one task, with its
tools, permissions, workspace and session. **Workflows** put roles on Claude
Code, Codex or the native harness and chain them into flows
([Harness and workflows](../guides/harness-and-workflows.md)). This page
groups what Garuda gives you the same way the docs tabs do. For every feature
with a command to try, see the [Feature index](../reference/features.md).

## Workflows: teams of roles and flows

A **role** names an exact harness and model (and its effort, permissions and
fallbacks) in `garuda.yaml`. A **flow** chains roles into steps, passes named
outputs (`plan`, `patch`, `review`) between them, and sends the coder back when
the reviewer requests changes, up to `max_rounds`.

- Ten packaged flows (`plan-build-review`, `pair`, `plan-only`,
  `research`, where a lead delegates web research to parallel subagents,
  `scout-plan-build-review`, `reviewed-plan`, the parallel review flows
  `dual-review` and `team-build`, `gated-build`, which waits for your
  sign-off on the plan, and `split-build-review`, where several coders edit
  separate parts at once), plus any you define yourself in `garuda.yaml`.
- Mix vendors in one flow: Codex builds, Claude Code reviews.
- Parallel reviewers, consults (one role asks another), and per-step prompts.
- **Checked flows**: the result counts only when your own checks pass.
- Long steps that run for hours over several harness sessions, with limits, a
  silence watchdog and worktree checkpoints.
- Resume a stopped flow without replaying finished steps, including after a
  usage limit.
- Packaged **starters** for common journeys: plan a change, turn feedback
  into a plan, build with an independent review, ask a role.

Read: [Workflows](../workflows/index.md) ·
[Your first flow](../workflows/first-flow.md) ·
[Roles](../workflows/roles.md) ·
[Checked flows](../workflows/checked-flows.md) ·
[Recovery](../workflows/recovery.md)

## Harness: one agent, done carefully

- **Any model:** any LiteLLM provider with an API key, or a local
  OpenAI-compatible server with no key, with retries,
  streaming, reasoning settings, prompt caching and cost accounting.
- **Tools:** file reads and edits, bounded search, shell and background
  jobs, documents, web fetch, language servers, an optional browser tool, and
  your own Python tools and MCP servers.
- **Permissions:** modes (`smart`, `readonly`, `auto`, `yolo`), path and
  command rules, read-only and no-edits runs, and approvals for risky actions
  that you can answer from another terminal or the browser.
- **Workspaces:** `local`, `tmux`, `sandbox` (Bubblewrap or macOS Seatbelt),
  `docker` and `remote` Docker, and per-session Git worktrees merged only
  after checks pass.
- **Verified, not claimed:** the agent saying "done" is a *self-check*. A
  session is *verified* only by an acceptance check you trust: `--check
  COMMAND`, a `checks:` entry in `garuda.yaml`, or a project check file you
  trusted. A check that changes the code it checks cannot pass.
- **Sessions:** every run is saved with its events, usage, cost and
  workspace changes. Resume, fork an earlier context, reuse another session's
  brief, and run tasks in the background.
- **Your own agents:** versioned agent definitions, project instructions,
  skills, hooks, structured JSON output, and memory notes that only you
  accept.

Read: [Harness](../harness/index.md) ·
[Permissions](../harness/permissions.md) ·
[Workspaces and sandboxes](../harness/workspaces.md) ·
[Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks) ·
[Sessions](../harness/sessions.md) ·
[Agent definitions](../harness/agent-definitions.md)

## More features

- **External harnesses over ACP:** Claude Code, Codex, Cursor, OpenCode, Pi,
  Goose and oh-my-pi, each with your own login, plus custom ACP servers you
  declare. `garuda config check --probe` asks each harness whether it really
  offers the model, effort and mode your role names.
- **Routing and handoff:** routing rules for the starting runtime, skipping a
  harness whose subscription limit is used up, and handing a native session to
  Claude Code or Codex.
- **Usage and limits:** a usage ledger, provider limit readings, spend caps
  and per-runtime capacity.
- **Scheduled recovery:** Codex and Claude flows that stopped on a usage limit
  continue after the reset.
- **A local web dashboard:** sessions, flows, runs, approvals, usage, provider
  limits, setup diagnostics and starters in a browser on your machine.
- **Automation:** a headless CLI with stable exit codes, YAML recipes, and a
  JSON-RPC service and ACP server for scripts, CI and editors.

Read: [More features](../features/index.md) ·
[External harnesses](../guides/external-harnesses.md) ·
[Routing and handoff](../features/routing-and-handoff.md) ·
[Usage and limits](../features/usage-and-limits.md) ·
[Web dashboard](../guides/web-dashboard.md)

## SDK

`garuda.sdk` runs the harness from Python: one task, a multi-turn
conversation, custom tools and typed events, on the native harness or on
Claude Code or Codex. It has no flow API; drive flows through the CLI and read
their results as JSON.

Read: [SDK](../sdk/index.md) · [Run workflows from Python](../sdk/workflows.md)

## Evaluation

A Harbor adapter and ATIF trajectory export for benchmarks.

Read: [Evaluation](../evaluation/index.md)

## Next steps

- [Quick start](quickstart.md)
- [FAQs](faq.md)
- [Feature index](../reference/features.md): every feature with a command to try
