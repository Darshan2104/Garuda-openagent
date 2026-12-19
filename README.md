# Garuda Open Agent

> Configure the models you already use, then run them as a team: one plans,
> one builds, one reviews, and your own checks decide whether the work is done.

Garuda is an open-source runtime for multi-agent coding workflows. You name
**roles** in one `garuda.yaml` (a planner, a coder and an independent
reviewer, each on an exact harness and model), and Garuda runs them as a
**flow**: plan → build → review, with review rounds. Roles run on Claude Code,
Codex, Cursor, OpenCode, Pi, Goose or oh-my-pi through the Agent Client
Protocol with your own login, or on Garuda's native loop with any LiteLLM
provider API key. Every run is screened by permission rules, kept in the
workspace you choose (local, sandbox, Git worktree, Docker or remote Docker),
verified by checks you trust, and saved as a session you can inspect, resume
or hand on.

**Python:** 3.12+ · **License:** MIT · **Current release:** 1.2.0 ·
**Docs:** [darshan2104.github.io/Garuda-openagent](https://darshan2104.github.io/Garuda-openagent/)

## Quick start

Needs Python 3.12+, Git, and macOS or Linux (on Windows, use WSL 2). With a
Claude Code subscription (Node.js 22+), no API key:

```bash
git clone https://github.com/Darshan2104/Garuda-openagent.git && cd Garuda-openagent
python3.12 -m venv .venv && source .venv/bin/activate && python -m pip install -e .
npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
claude auth login
mkdir -p ~/.agent && cp -n examples/single-agent-claude/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
```

Then run a planner, coder and reviewer as one flow with the
[plan-build-review example](examples/plan-build-review/):

```bash
garuda flow run plan-build-review-local -t "Fix the failing test" --check "python -m pytest -q"
garuda flow show latest
garuda web --allow-workspace .
```

The [Quick start](docs/overview/quickstart.md) also covers Codex and the
API-key path; [Install and first run](docs/guides/getting-started.md)
explains every step. Model calls use your subscription quota or cost money.

Use Docker for untrusted work. Permission rules and the `sandbox` workspace
kind are guardrails; macOS Seatbelt reduces write/network blast radius but does
not confine host file reads.

## Documentation

| Section | Pages |
|---|---|
| **Get started** | [Introduction](docs/index.md) · [What Garuda offers](docs/overview/key-features.md) · [Quick start](docs/overview/quickstart.md) · [Install and first run](docs/guides/getting-started.md) · [How Garuda works](docs/guides/how-garuda-works.md) · [Harness and workflows together](docs/guides/harness-and-workflows.md) · [Tutorials](docs/use-cases/index.md) · [FAQs](docs/overview/faq.md) |
| **Harness** | [Overview](docs/harness/index.md) · [Models](docs/harness/models.md) · [Tools](docs/harness/tools.md) · [Permissions](docs/harness/permissions.md) · [Workspaces and sandboxes](docs/harness/workspaces.md) · [Sessions](docs/harness/sessions.md) · [Agent definitions](docs/harness/agent-definitions.md) |
| **Workflows** | [Overview](docs/workflows/index.md) · [Packaged flows, with diagrams](docs/workflows/starters.md#packaged-flows) · [Your first flow](docs/workflows/first-flow.md) · [Roles](docs/workflows/roles.md) · [Defining flows](docs/workflows/defining-flows.md) · [Checked flows](docs/workflows/checked-flows.md) · [Recovery](docs/workflows/recovery.md) · [Configuration](docs/workflows/configuration.md) |
| **More features** | [Overview](docs/features/index.md) · [External harnesses](docs/guides/external-harnesses.md) · [Routing and handoff](docs/features/routing-and-handoff.md) · [Usage and limits](docs/features/usage-and-limits.md) · [Web dashboard](docs/guides/web-dashboard.md) · [CI and scripts](docs/features/ci-and-scripts.md) · [GitHub Action](docs/features/github-action.md) |
| **SDK** | [Overview](docs/sdk/index.md) · [Run the harness](docs/sdk/harness.md) · [Conversations](docs/sdk/conversations.md) · [Workflows from Python](docs/sdk/workflows.md) |
| **Blog** | [How it works](docs/how-it-works/index.md) |
| **Reference** | [CLI](docs/reference/cli.md) · [Configuration](docs/reference/configuration.md) · [Cheat sheet](docs/reference/cheat-sheet.md) · [Feature index](docs/reference/features.md) · [Troubleshooting](docs/reference/troubleshooting.md) |
| **Evaluation** | [Overview](docs/evaluation/index.md) · [Terminal-Bench](docs/evaluation/terminal-bench.md) |
| **Contributing** | [AGENTS.md](AGENTS.md) · [Architecture](docs/ARCHITECTURE.md) · [Module map](docs/MODULES.md) · [Development](docs/development/development.md) · [Backlog](docs/BACKLOG.md) |

[`examples/`](examples/) holds copy-paste configs with expected output: one
agent on Claude Code, plan → build → review, review loops, parallel
reviewers, long runs in a worktree, mixed harnesses, the Python SDK and the
dashboard.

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
