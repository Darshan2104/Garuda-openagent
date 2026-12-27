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

![Terminal recording: garuda init writes the roles, then a plan-build-review flow on the practice repository. The reviewer sends the first build back, approves the second, and the test check passes.](https://raw.githubusercontent.com/Darshan2104/Garuda-openagent/main/docs/assets/demo.gif)

*A real run, with idle time cut: a planner and a coder on Claude Haiku, a
reviewer on Claude Sonnet. The reviewer sent the first build back, approved the
second, and the tests passed.*

## Quick start

Needs Python 3.12+, Git, and macOS or Linux (on Windows, use WSL 2). With
[uv](https://docs.astral.sh/uv/) and a Claude Code subscription (Node.js 22+),
no clone and no API key:

```bash
uv tool install git+https://github.com/Darshan2104/Garuda-openagent
npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
claude auth login
garuda init --flows plan-build-review --model claude=haiku --model claude=sonnet --yes
garuda starter example reconnect ~/garuda-reconnect && cd ~/garuda-reconnect
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
```

`pipx install git+https://github.com/Darshan2104/Garuda-openagent` installs the
same `garuda` command. `garuda init` writes `~/.agent/garuda.yaml`: a planner
and a coder on `haiku`, an independent reviewer on `sonnet`, and the flows that
use them. Then run all three as one flow on the practice repository:

```bash
garuda flow run plan-build-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
garuda flow show latest
garuda web --allow-workspace .
```

For a bigger task you can list the agents and let a lead agent split the work
between them. This is a [dynamic workflow](docs/use-cases/dynamic-workflow.md): off
by default, and it costs several times one agent.

No subscription? A local OpenAI-compatible model server needs no account and
no key: see [Quick start](docs/overview/quickstart.md#2-connect-a-model).

The [Quick start](docs/overview/quickstart.md) also covers Codex, the API-key
path and installing from a checkout; [Install and first run](docs/guides/getting-started.md)
explains every step. Model calls use your subscription quota or cost money.

Use Docker for untrusted work. Permission rules and the `sandbox` workspace
kind are guardrails; macOS Seatbelt reduces write/network blast radius but does
not confine host file reads.

## Documentation

| Section | Pages |
|---|---|
| **Get started** | [Introduction](docs/index.md) · [What Garuda offers](docs/overview/key-features.md) · [Quick start](docs/overview/quickstart.md) · [Install and first run](docs/guides/getting-started.md) · [How Garuda works](docs/guides/how-garuda-works.md) · [Harness and workflows together](docs/guides/harness-and-workflows.md) · [Tutorials](docs/use-cases/index.md) · [FAQs](docs/overview/faq.md) |
| **Harness** | [Overview](docs/harness/index.md) · [Models](docs/harness/models.md) · [Tools](docs/harness/tools.md) · [Permissions](docs/harness/permissions.md) · [Workspaces and sandboxes](docs/harness/workspaces.md) · [Sessions](docs/harness/sessions.md) · [Agent definitions](docs/harness/agent-definitions.md) |
| **Workflows** | [Overview](docs/workflows/index.md) · [Packaged flows, with diagrams](docs/workflows/starters.md#packaged-flows) · [Your first flow](docs/workflows/first-flow.md) · [Roles](docs/workflows/roles.md) · [Defining flows](docs/workflows/defining-flows.md) · [Dynamic workflows](docs/workflows/orchestrate.md) · [Checked flows](docs/workflows/checked-flows.md) · [Recovery](docs/workflows/recovery.md) · [Configuration](docs/workflows/configuration.md) |
| **Features** | [Overview](docs/features/index.md) · [External harnesses](docs/guides/external-harnesses.md) · [Routing and handoff](docs/features/routing-and-handoff.md) · [Usage and limits](docs/features/usage-and-limits.md) · [Web dashboard](docs/guides/web-dashboard.md) · [Triggers](docs/features/triggers.md) · [CI and scripts](docs/features/ci-and-scripts.md) · [GitHub Action](docs/features/github-action.md) |
| **SDK** | [Overview](docs/sdk/index.md) · [Run the harness](docs/sdk/harness.md) · [Conversations](docs/sdk/conversations.md) · [Workflows from Python](docs/sdk/workflows.md) |
| **Internals** | [How it works](docs/how-it-works/index.md) |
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
pip install -e ".[observability]"   # OpenTelemetry export, for Python programs that turn it on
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
