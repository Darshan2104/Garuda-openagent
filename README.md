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
| **Overview** | [Introduction](docs/index.md) · [Quick start](docs/overview/quickstart.md) · [Key features](docs/overview/key-features.md) · [FAQs](docs/overview/faq.md) |
| **Usage** | [Install and first run](docs/guides/getting-started.md) · [How Garuda works](docs/guides/how-garuda-works.md) · [Your first flow](docs/workflows/first-flow.md) · [Configure models, harnesses and roles](docs/guides/configuration.md) · [External harnesses](docs/guides/external-harnesses.md) · [Agent definitions](docs/harness/agent-definitions.md) · [Sessions and flows](docs/guides/sessions-and-flows.md) · [Safety and workspaces](docs/guides/safety-and-workspaces.md) · [Web dashboard](docs/guides/web-dashboard.md) · [Use cases](docs/use-cases/index.md) |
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
