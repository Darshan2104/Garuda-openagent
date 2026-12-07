# The Garuda harness

Garuda's own agent loop: one model, its tools, and the controls around them.
You give it a task; it calls a model, runs the tools the model asks for
(read, edit, shell, search, web and more), screens every call against your
permissions, and keeps going until the work is done or a budget runs out.
Every run is saved as a session you can inspect, resume or fork.

This section covers the harness on its own. Multi-agent workflows, which run
steps on Claude Code, Codex or this harness, are in
[Workflows](../workflows/index.md).

## What it needs

The native harness calls a model itself, so it needs one of:

- **A provider API key**, such as `OPENROUTER_API_KEY` (the default model is on
  OpenRouter), `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. Any
  [LiteLLM](https://docs.litellm.ai/docs/providers) `provider/model` name works.
- **A local OpenAI-compatible model server**, configured as a model alias in
  `~/.agent/settings.yaml` ([Models and providers](models.md#use-a-local-model)).

An external harness (Claude Code, Codex, OpenCode) is different: it uses its
own CLI login or subscription and its own tools, and Garuda drives it over ACP.
None of the pages in this section apply inside an external harness unless they
say so.

## A five-minute first run

Install Garuda (see [Install and first run](../guides/getting-started.md)), then:

```bash
export OPENROUTER_API_KEY=...   # placeholder: use your own key
cd /path/to/project
garuda run --mode readonly -t "Explain how this project is organized"
```

The first line Garuda prints, `[garuda] reasoning=…`, names the model and
where that choice came from. The answer prints at the end, and the run is
saved:

```bash
garuda sessions
garuda sessions show latest
```

Now let it change something, with a check you trust:

```bash
git status   # start from a clean tree so you can review the diff
garuda run -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
git diff
```

Or work with it turn by turn and approve risky actions yourself:

```bash
garuda chat --workspace .
```

## Pages in this section

| Page | What it covers |
|---|---|
| [Run and chat](run-and-chat.md) | `garuda run` for one headless task, `garuda chat` for an interactive session, output and exit codes |
| [Models and providers](models.md) | Picking the model, API keys, model aliases, local models |
| [Modes](modes.md) | Run modes (`interactive`, `readonly`, `eval`, `rigorous`) and the packaged `build`, `plan` and `explore` agents |
| [Permissions](permissions.md) | Permission modes, allow/ask/deny rules for tools, paths and commands |
| [Built-in tools](tools.md) | Every tool the harness can give a model, and how to choose them |
| [Browser tool](browser.md) | Let an agent use your real browser through a local bridge |
| [Workspaces and sandboxes](workspaces.md) | Local, tmux, Docker, remote, container and OS-sandbox workspaces, and Git worktrees |
| [Project instructions (AGENTS.md)](project-instructions.md) | Standing instructions for every run in a project |
| [Agent definitions](agent-definitions.md) | Your own agents: instructions, tools, permissions, limits |
| [Skills](skills.md) | Procedures the agent reads on demand |
| [MCP servers](mcp.md) | Tools, resources and prompts from MCP servers |
| [Hooks and reminders](hooks.md) | Shell hooks around tool calls, and conditional reminders |
| [Custom Python tools](python-tools.md) | Write your own tools in Python |
| [Subagents and editing workers](subagents.md) | Delegate part of a task to a child agent or a cheaper model |
| [Memory notes](memory.md) | Notes the agent proposes and you accept |
| [Language servers and diagnostics](language-servers.md) | Code navigation through a language server, and post-edit checks |
| [Sessions](sessions.md) | Resume, fork, name, briefs, background runs, approvals |
| [Context management](context.md) | How long runs stay inside the context window |
| [Budgets and acceptance checks](budgets-and-checks.md) | Turn, time, token and cost caps, and your own checks |

## Where settings live

| File | Scope | Holds |
|---|---|---|
| `~/.agent/settings.yaml` | You, all projects (trusted) | Models, hooks, reminders, language servers, browser, trust switches |
| `~/.agent/mcp.json` | You, all projects (trusted) | MCP servers |
| `~/.agent/agents/`, `~/.agent/skills/`, `~/.agent/AGENTS.md` | You, all projects | Your agents, skills and instructions |
| `.agent/settings.yaml` | One project | Project defaults; cannot enable code execution on its own |
| `.agent/mcp.json` | One project | Project MCP servers (start only after `garuda mcp trust`) |
| `.agent/agents/`, `.agent/skills/`, `.agent/tools/` | One project | Project agents, skills, opt-in Python tools |
| `AGENTS.md` or `GARUDA.md` | One project | Instructions added to every run |

`.garuda/` is accepted as an older spelling of `.agent/`, both in your home
directory and in a project. Set `GARUDA_GLOBAL_SETTINGS` to read your global
settings from another path. Files in a repository are treated as untrusted:
they can propose but cannot enable hooks, Python tools or new model endpoints.

## Harness or workflow?

Use the harness alone when one agent with your API key (or a local model) is
enough. Use a workflow when you want several roles, other harnesses such as
Claude Code or Codex, or a checked plan-build-review loop. The two combine: a
workflow step can run on this harness. See
[Harness and workflows together](../guides/harness-and-workflows.md).

## See also

- How it works: [How the native harness runs a task](../how-it-works/native-harness-loop.md).
- [CLI reference](../reference/cli.md) and
  [Configuration reference](../reference/configuration.md)
- Tutorials: [Explore safely](../use-cases/explore.md),
  [Change code](../use-cases/change-code.md),
  [Teach it your project](../use-cases/customize.md)
