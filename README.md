# Garuda Open Agent

> A provider-agnostic runtime for models and coding harnesses.

Garuda is a provider-agnostic coding-agent harness for terminal and software
engineering work. It combines a configurable agent loop with real tools,
workspaces, permissions, context management, evidence-based completion, sessions,
MCP, and observability.

**Python:** 3.12+ · **License:** MIT · **Current release:** 1.2.0

## What it does

- Runs LiteLLM-supported providers with retries, streaming APIs, reasoning support,
  prompt caching, concurrency control, and reproducible cost accounting.
- Gives agents safe, inspectable tools for shell, files, edits, search, documents,
  tmux, web access, MCP, skills, custom tools, and subagents.
- Persists sessions, event logs and trajectories, and labels evidence-free
  completion as `self_check: no_evidence`; eval and rigorous modes require evidence.
- Verifies results with checks you choose (`--check`, trusted project checks),
  kept apart from the agent's own completion check.
- Runs locally, in a sandbox, tmux, Docker, or a remote Docker environment, and
  in per-session Git worktrees merged only after checks pass in Docker.
- Queues background runs under per-runtime capacity, with approvals you can
  answer from another terminal or the dashboard.
- Lets you define agents (`garuda agent new`), name roles with exact models,
  and run plan → build → review flows with independent reviews and consults.
- Provides a CLI, SDK, JSON-RPC job service, and local web dashboard.
- Launches subscription-backed coding harnesses through ACP and supports
  native-to-ACP handoff while preserving Garuda's native runtime. Garuda records
  ACP lifecycle and workspace changes, but does not apply its native completion
  verifier to ACP results. See [External harnesses](docs/guides/external-harnesses.md).

## Quick start

Needs Python 3.12+, Git, and macOS or Linux (on Windows, use WSL 2).

```bash
git clone https://github.com/Darshan2104/Garuda-openagent.git
cd Garuda-openagent
python3.12 -m venv .venv && source .venv/bin/activate
python -m pip install -e .
```

Then connect a model in one of two ways.

**With a Claude Code subscription (no API key).** Install Node.js 22+, then:

```bash
npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
claude auth login
mkdir -p ~/.agent && cp -n examples/single-agent-claude/garuda.yaml ~/.agent/garuda.yaml
garuda runtime inspect claude
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
```

Codex and OpenCode work the same way; see
[Vendor setup](docs/guides/external-harnesses.md#vendor-setup).

**With a provider API key (Garuda's native loop).**

```bash
export OPENROUTER_API_KEY=sk-or-...
garuda run -t "List all Python files in the current directory" --mode readonly
```

The native loop's built-in default is DeepSeek through OpenRouter; choose
another model and matching credential with `--model` or `GARUDA_MODEL`.
Model-backed runs can incur provider charges or use subscription quota.

Next, run a team of agents: [Your first flow](docs/guides/first-flow.md)
defines a planner, coder and reviewer and runs them as one flow.
[`examples/`](examples/) holds copy-paste configs for review loops, parallel
reviewers, long runs in a worktree, mixed harnesses, the Python SDK and the
dashboard. With the [plan-build-review example](examples/plan-build-review/)
in your `~/.agent/garuda.yaml`:

```bash
garuda flow run plan-build-review-local -t "Fix the failing test" --check "python -m pytest -q"
garuda flow show latest
garuda web --allow-workspace .
```

Use Docker for untrusted work. Permission rules and the `sandbox` workspace kind
are guardrails; macOS Seatbelt reduces write/network blast radius but does not
confine host file reads.

## Documentation

Start with the [documentation index](docs/index.md), or read the searchable site at
[darshan2104.github.io/Garuda-openagent](https://darshan2104.github.io/Garuda-openagent/).

| Start here | Then |
|---|---|
| [Quickstart](docs/guides/getting-started.md): install and run a first task | [Use cases](docs/use-cases/index.md): recipes from easy to hard |
| [Your first flow](docs/guides/first-flow.md): plan, build and review with roles | [Examples](examples/): runnable configs with expected output |
| [How Garuda works](docs/guides/how-garuda-works.md): runtimes, workspaces, modes, sessions | [Command builder](docs/guides/command-builder.md): click to build a command |
| [Cheat sheet](docs/reference/cheat-sheet.md): everyday commands | [Troubleshooting](docs/reference/troubleshooting.md): common problems |
| [Feature index](docs/reference/features.md): every feature and its demo | [Teams of roles](docs/use-cases/teams.md): roles, flows, reviews |

Guides: [Safety and workspaces](docs/guides/safety-and-workspaces.md) ·
[Configuration](docs/guides/configuration.md) ·
[Agent definitions](docs/guides/agents.md) ·
[Sessions and flows](docs/guides/sessions-and-flows.md) ·
[External harnesses](docs/guides/external-harnesses.md) ·
[Web dashboard](docs/guides/web-dashboard.md) ·
[CLI reference](docs/reference/cli.md) ·
[Evaluation](docs/evaluation/index.md)

Contributors and coding agents should start with [AGENTS.md](AGENTS.md), then
[Architecture](docs/ARCHITECTURE.md) and
[Development](docs/development/development.md). Open work is in the
[backlog](docs/BACKLOG.md).

## Installation extras

```bash
pip install -e ".[docs]"            # PDF and spreadsheet readers
pip install -e ".[site]"            # MkDocs documentation site
pip install -e ".[eval]"            # Harbor integration
pip install -e ".[observability]"   # OpenTelemetry export
```

## Development

```bash
python -m pip install -e ".[dev]"
pytest -q
pip install ruff   # not part of the dev extra
ruff check garuda tests
```

See [Development](docs/development/development.md) for reproducible dependency
checks and optional live integration tests.

## License

MIT — see [LICENSE](LICENSE).

Contributing: [CONTRIBUTING.md](CONTRIBUTING.md) ·
Security reports: [SECURITY.md](SECURITY.md).
