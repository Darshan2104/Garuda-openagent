# Harness and workflows together

Garuda has two parts. The **harness** runs one agent on Garuda's own loop and
tools. **Workflows** run several agents as roles in a flow. This page shows
how to use each one alone, and four ways to combine them.

## The two parts side by side

| | Harness | Workflows |
|---|---|---|
| What it is | One agent: a model, Garuda's tools, and Garuda's permission checks | Several agents: roles chained into a flow of steps |
| You start it with | `garuda run -t "…"` or `garuda chat` | `garuda flow run NAME -t "…"` |
| You configure it with | Flags, agent definitions, `AGENTS.md`, skills, MCP servers, hooks | Roles and flows in `garuda.yaml` |
| Who runs the model | Garuda | Each role's harness: Claude Code, Codex, OpenCode and others, or Garuda's own |
| Credentials | A provider API key or a local model | Each external harness's own login; an API key only for roles on `harness: native` |
| Who screens tool calls | Garuda, on every call | An external harness screens its own, inside the mode Garuda allows |
| What you get at the end | One session | One flow record plus a session per step |

## Use the harness alone

Pick this when one agent is enough and you want close control over what it
may do.

```bash
garuda run --mode readonly -t "Explain how retries work in this repository"
garuda chat
```

Everything in the [Harness](../harness/index.md) section applies:
[permissions](../harness/permissions.md), [modes](../harness/modes.md),
[skills](../harness/skills.md), [MCP servers](../harness/mcp.md),
[hooks](../harness/hooks.md) and
[project instructions](../harness/project-instructions.md).

## Use workflows alone

Pick this when you want different models to plan, build and review, or when
you want to use a Claude Code or Codex subscription instead of an API key.

```yaml
version: 1
roles:
  planner:  {harness: claude, model_id: sonnet, permissions: smart, harness_mode: default}
  coder:    {harness: codex, model_id: gpt-6.2-sol, effort: high, permissions: auto}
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

```bash
garuda flow run build-and-review -t "Add a --dry-run flag to the export command"
garuda flow show latest
```

No step here uses Garuda's own harness, so no API key is needed. Each harness
uses its own tools and its own login. Start at
[Workflows](../workflows/index.md).

## Use them together

### 1. Garuda's harness as a role in a flow

Give a role `harness: native` and it runs on Garuda's own loop, with Garuda's
tools and permission checks, inside the flow. This is the way to put a
provider-API or local model next to subscription harnesses.

```yaml
roles:
  scout:    {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731, permissions: readonly, write_policy: no-edits}
  coder:    {harness: claude, model_id: sonnet, permissions: smart}
```

A native role needs a provider API key (or a local model endpoint); the other
roles keep using their own logins. See [Roles](../workflows/roles.md).

### 2. Run a single task as a role

You do not need a flow to use a role. The same role definition runs one task:

```bash
garuda run --role coder -t "Fix the failing date parser test"
```

This is a single-agent run with the role's harness, model and permissions. It
is the quickest way to try a role before you put it in a flow.

### 3. Hand a harness session to another harness

Start work on Garuda's harness, then move the session to an external harness
when you want a different model to continue:

```bash
garuda runtime handoff --session latest --to claude
garuda runtime handoff --session latest --to claude --confirm
```

The first command previews the handoff; `--confirm` performs it. See
[Routing and handoff](../features/routing-and-handoff.md).

### 4. Let one role ask another a question

A native role can **consult** another role: it asks one read-only question
mid-task and gets one answer back.

```yaml
roles:
  coder:   {harness: native, model_id: provider/model-a, consult: [planner]}
  planner: {harness: native, model_id: provider/model-b}
```

Consult limits are set under `consults` in `garuda.yaml`; see the
[Configuration reference](../reference/configuration.md#consults).

## What both parts share

- **Sessions.** Every harness run and every flow step is a session. The same
  commands list, show and resume them. See [Sessions](../harness/sessions.md).
- **Workspaces.** Both can work in your checkout or in an isolated Git
  worktree. See [Workspaces and sandboxes](../harness/workspaces.md).
- **Acceptance checks.** `--check` verifies a single run and a flow the same
  way: with a command you trust. See
  [Budgets and acceptance checks](../harness/budgets-and-checks.md) and
  [Checked flows](../workflows/checked-flows.md).
- **The dashboard.** `garuda web` shows runs, flows, approvals and usage in
  one place. See [Web dashboard](web-dashboard.md).
- **The SDK.** Python code can run the harness directly and start flows. See
  [Python SDK](../sdk/index.md).

## What does not carry over

Skills, MCP servers, hooks, path permission rules and Garuda's built-in tools
belong to Garuda's harness. A role on Claude Code or Codex does not see them:
it uses that harness's own tools and settings. If a step needs a Garuda skill
or an MCP server you configured in Garuda, give that step a `harness: native`
role.

## Next steps

- [Harness overview](../harness/index.md)
- [Workflows overview](../workflows/index.md)
- [How Garuda works](how-garuda-works.md)
- [Tutorials](../use-cases/index.md)
