# Quickstart

Go from nothing to your first Garuda run in about five minutes. You will
install Garuda, add a model key, run a read-only task, and open the saved
session.

<p class="gd-facts">Needs: Python 3.12+, Git, macOS or Linux, and an API key for a model provider ·
Runs read-only</p>

```mermaid
flowchart LR
  A["1 · Install"] --> B["2 · Add a model key"] --> C["3 · Run a read-only task"] --> D["4 · Find the session"] --> E["5 · Continue it"]
```

## 1. Install

```bash
git clone https://github.com/Darshan2104/Garuda-openagent.git
cd Garuda-openagent
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
garuda --help
```

!!! note "Windows"
    Native Windows is not supported or tested in CI. Garuda relies on POSIX
    process control, so run these steps inside WSL 2.

!!! tip "Python and virtual environments"
    If `python3.12` isn't found, install Python 3.12 or newer and use that
    interpreter to create the virtual environment. The virtual environment
    also avoids `externally-managed-environment` errors from system Python.

If `garuda --help` lists the commands, you are ready.

??? note "Optional extras"

    | Install | Adds |
    |---|---|
    | `pip install -e ".[docs]"` | PDF and spreadsheet readers |
    | `pip install -e ".[tui]"` | Rich terminal output |
    | `pip install -e ".[eval]"` | Harbor benchmark integration |
    | `pip install -e ".[observability]"` | OpenTelemetry export |
    | `pip install -e ".[site]"` | MkDocs, to build these docs |
    | `pip install -e ".[dev]"` | pytest, for contributors |

## 2. Add a model key

!!! tip "Only have a Claude Code or Codex subscription?"
    Garuda's native runtime needs a provider API key. To use a subscription,
    install Node.js 22+ (recommended for either harness), the vendor CLI
    (logged in), and its ACP adapter. Node 22+ is required by the checked Claude
    packages; the checked Codex package path has a published floor of Node 20+.
    Follow [Install a harness](../use-cases/advanced.md#install-a-harness),
    then the [Codex and Claude Code example](../use-cases/codex-and-claude.md).
    Garuda never reads or converts the vendor login.

The built-in default model is `openrouter/deepseek/deepseek-v4-flash-0731`, so
the simplest start is an [OpenRouter](https://openrouter.ai/) key:

```bash
export OPENROUTER_API_KEY=sk-or-...   # placeholder: use your own key
```

To use another provider, set `GARUDA_MODEL` to a
[LiteLLM model name](https://docs.litellm.ai/docs/providers) and export that
provider's key:

| Provider | `GARUDA_MODEL` | Key variable |
|---|---|---|
| OpenRouter (default) | leave unset, or `openrouter/<vendor>/<model>` | `OPENROUTER_API_KEY` |
| Anthropic | `anthropic/<model-id>` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai/<model-id>` | `OPENAI_API_KEY` |
| Any other LiteLLM provider | `<provider>/<model-id>` | The variable that provider documents |

You can also choose a model for a single run with `--model provider/model`.

!!! warning "Cost and data"
    Model calls can cost money. The task text, and whatever the agent reads
    (file contents, command output), is sent to the model provider. Don't
    start in a directory that holds secrets you don't want to share with that
    provider.

## 3. Run a read-only task

With the virtual environment still active, go to any project you want to
understand and run:

```bash
cd /path/to/your/project
garuda run --mode readonly -t "Summarize this repository and identify its main entry points"
```

You will see:

1. a line such as `[garuda] reasoning=<model> (...)`, naming the model in use;
2. the agent's final answer;
3. an exit status of `0` on success, or non-zero if the run failed.

!!! info "What read-only means"
    `--mode readonly` blocks Garuda's file-writing tools and any shell command
    that isn't a plain inspection command. It is a guardrail with
    [known gaps](safety-and-workspaces.md#read-only-mode-limits), not a sandbox.
    To run untrusted code, use a
    [Docker workspace](../use-cases/change-code.md#run-untrusted-code-in-docker).

## 4. Find the saved session

Every `garuda run` is saved as a session. List the recent ones:

```bash
garuda sessions
garuda sessions show latest
```

The table shows each session's ID prefix, name, state, queue position, update
time, and task. `sessions show` prints one session in full, including its
outcome and its **verification**, which stays `unavailable` until a check you
trust runs (see [Level 2](../use-cases/change-code.md#verify-the-result-with-your-own-check)).
The files live under `~/.agent/sessions/<id>/`; set `GARUDA_SESSIONS_DIR` to
store them somewhere else.

```text
~/.agent/sessions/<id>/
├── meta.json      # task, model, agent, workspace, status, timestamps
├── messages.json  # the conversation, used to resume
└── events.jsonl   # append-only log of everything that happened
```

## 5. Continue the conversation

Ask a follow-up that builds on the last run:

```bash
garuda run --mode readonly --resume latest -t "Now explain how the tests are organized"
```

`--resume` takes `latest` (this project's newest), a session name, a full
session ID, or a unique prefix from `garuda sessions`. Garuda starts a new session linked to the old one, so the
original record is never overwritten.

## 6. Optional: name your roles

For CLI, login, and ACP adapter prerequisites, see
[Install a harness](../use-cases/advanced.md#install-a-harness).

If you use Claude Code or Codex alongside Garuda, `garuda init` proposes a
`garuda.yaml` with `scout`, `planner`, `coder` and `reviewer` roles (it only
looks harness names up on your `PATH`; nothing is run). When Claude Code is
installed, every role uses it; otherwise the roles use the harnesses it finds,
and `init` says so. Without a
[confinement image](safety-and-workspaces.md#read-only-external-harnesses-run-in-docker),
the scout, planner and reviewer are read-only by a guardrail, not by Docker:
they run in Claude Code's `default` mode with a short read-only
`approvals.allow` list, so every edit asks and is denied inside a flow, and the
packaged flows are copied into the file without their `no-edits` steps. Set
`harnesses.claude.confinement.image` and run `garuda init` again for confined
`no-edits` roles. `--model claude=<id>` picks the model.
It shows the file and writes it only after you say yes. `garuda init --project`
proposes the checks for this repository from its marker files
(`pyproject.toml`, `package.json`, …) and, once you confirm in a terminal,
writes the project file and trusts it.

```bash
garuda init
garuda doctor        # configuration, harness logins, leases and worktrees
garuda config show   # the effective configuration and where each value came from
```

## You're set up. What next?

<div class="grid cards" markdown>

-   :material-stairs: **Try the use cases**

    ---

    Short, copy-paste recipes ordered from easy to hard.

    [:octicons-arrow-right-24: Use cases](../use-cases/index.md)

-   :material-console: **Build a command**

    ---

    Click through choices and copy a ready-to-run command.

    [:octicons-arrow-right-24: Command builder](command-builder.md)

-   :material-lightbulb-on-outline: **Understand the model**

    ---

    Runtimes, workspaces, modes, and sessions in one page.

    [:octicons-arrow-right-24: How Garuda works](how-garuda-works.md)

-   :material-lifebuoy: **Something went wrong?**

    ---

    Common install, key, and workspace problems.

    [:octicons-arrow-right-24: Troubleshooting](../reference/troubleshooting.md)

</div>
