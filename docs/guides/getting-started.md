# Install and first run

This is the full walkthrough for a new user: install Garuda, choose how
models run, connect a harness or an API key, run a first task, and find and
continue the saved session. If you only want the five-minute version, see the
[Quickstart](../overview/quickstart.md). This page uses the **harness**: one
agent on one task ([Harness](../harness/index.md)). When you are done here,
[Your first flow](../workflows/first-flow.md) takes you on to **workflows**: a
team of roles that plan, build and review ([Workflows](../workflows/index.md)).

<p class="gd-facts">Before you start: Python 3.12+, Git, macOS or Linux · and either a
Claude Code, Codex or OpenCode login, a model provider API key, or a local
OpenAI-compatible model server</p>

```mermaid
flowchart LR
  A["1 · Install"] --> B["2 · Choose how models run"] --> C["3 · Connect"] --> D["4 · First run"] --> E["5 · Find the session"] --> F["6 · Continue it"]
```

## 1. Install

=== "uv tool"

    ```bash
    uv tool install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --help
    ```

=== "pipx"

    ```bash
    pipx install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --help
    ```

=== "Checkout with pip"

    ```bash
    git clone https://github.com/Darshan2104/Garuda-openagent.git
    cd Garuda-openagent
    python3.12 -m venv .venv
    source .venv/bin/activate
    python -m pip install -e .
    garuda --help
    ```

=== "Checkout with uv"

    ```bash
    git clone https://github.com/Darshan2104/Garuda-openagent.git
    cd Garuda-openagent
    uv venv --python 3.12
    source .venv/bin/activate
    uv pip install -e .
    garuda --help
    ```

If `garuda --help` lists the commands, Garuda is installed. `uv tool` and
`pipx` put `garuda` on your PATH in its own environment: nothing to clone or
activate, and `uv tool upgrade garuda-openagent` (or `pipx upgrade
garuda-openagent`) updates it. With a checkout, which you need to change
Garuda itself or to copy from `examples/`, keep the virtual environment active
(`source .venv/bin/activate`) in every new terminal.

!!! note "Windows"
    Native Windows is not supported or tested in CI. Garuda relies on POSIX
    process control, so run these steps inside WSL 2.

!!! tip "Python and virtual environments"
    If `python3.12` isn't found, install Python 3.12 or newer and use that
    interpreter to create the virtual environment. The virtual environment
    also avoids `externally-managed-environment` errors from system Python.

??? note "Optional extras"

    | Install | Adds |
    |---|---|
    | `pip install -e ".[docs]"` | PDF and spreadsheet readers |
    | `pip install -e ".[tui]"` | Rich terminal output |
    | `pip install -e ".[eval]"` | Harbor benchmark integration |
    | `pip install -e ".[observability]"` | OpenTelemetry export |
    | `pip install -e ".[site]"` | MkDocs, to build these docs |
    | `pip install -e ".[dev]"` | pytest, for contributors |

## 2. Choose how models run

Garuda does not ship a model. Each run goes to one of two kinds of runtime:

| | External harness | Native loop |
|---|---|---|
| What runs the agent | Claude Code, Codex or OpenCode, launched by Garuda over ACP | Garuda's own agent loop, calling a model API |
| What you need | Node.js 22+, the vendor CLI logged in with your own account, and (for Claude Code and Codex) its ACP adapter | A provider API key, such as `OPENROUTER_API_KEY`, or a local OpenAI-compatible model configured as an alias with `api_base` |
| Cost | Your subscription or the vendor's own billing | Per-token API charges |
| Works for | `garuda run` with a role or `--runtime`, flows, the dashboard's flows and role runs, the Python SDK | Everything, including `garuda chat`, the dashboard's Chat page, `garuda serve` jobs, recipes, subagents, MCP servers and `--mode eval`/`rigorous` |

Most people start with a harness they already pay for. You can use both: a
flow can mix them step by step. The full split is in
[API key or subscription](../harness/index.md#what-it-needs).

## 3. Connect a model

=== "Claude Code (no API key)"

    Install [Node.js 22+](https://nodejs.org/en/download) with npm, then:

    ```bash
    npm install -g @anthropic-ai/claude-code
    claude auth login     # sign in with your Claude account
    npm install -g @agentclientprotocol/claude-agent-acp@0.110.1
    garuda runtime inspect claude
    ```

    The last command should print `claude (acp): available`,
    `auth: authenticated` and `claude: logged in`. Garuda never reads or
    copies the login; it only launches the adapter, which uses it.

    Now tell Garuda which model to use. Create `~/.agent/garuda.yaml` (merge
    the `roles` entry by hand if the file already exists):

    ```yaml
    # ~/.agent/garuda.yaml
    version: 1
    defaults: {role: coder}
    roles:
      coder: {harness: claude, model_id: haiku, effort: low, permissions: smart}
    ```

    ```bash
    garuda config check --probe
    ```

    expects `[ok] coder: claude haiku — claude 0.110.1 offers effort=low, ...`.
    `model_id` is an exact Claude Code model id: `haiku`, `sonnet`, `opus`, or
    a full id. `defaults.role` makes a plain `garuda run` use this role. Every
    `garuda.yaml` key is in the [Configuration reference](../reference/configuration.md).

=== "Codex or OpenCode (no API key)"

    Install and log in following
    [Vendor setup](external-harnesses.md#vendor-setup), check it with
    `garuda runtime inspect codex` (or `opencode`), then create
    `~/.agent/garuda.yaml` with one role:

    ```yaml
    # ~/.agent/garuda.yaml
    version: 1
    defaults: {role: coder}
    roles:
      coder: {harness: codex, model_id: gpt-6.2-sol, permissions: smart}
      # OpenCode instead: {harness: opencode, permissions: auto}
      # (OpenCode takes its model from its own config, and needs auto or yolo)
    ```

    Run `garuda config check --probe` to confirm the harness offers the model.

=== "API key (native loop)"

    The built-in default model is `openrouter/deepseek/deepseek-v4-flash-0731`,
    so the simplest start is an [OpenRouter](https://openrouter.ai/) key:

    ```bash
    export OPENROUTER_API_KEY=sk-or-...   # placeholder: use your own key
    ```

    To use another provider, set `GARUDA_MODEL` to a
    [LiteLLM model name](https://docs.litellm.ai/docs/providers) and export
    that provider's key:

    | Provider | `GARUDA_MODEL` | Key variable |
    |---|---|---|
    | OpenRouter (default) | leave unset, or `openrouter/<vendor>/<model>` | `OPENROUTER_API_KEY` |
    | Anthropic | `anthropic/<model-id>` | `ANTHROPIC_API_KEY` |
    | OpenAI | `openai/<model-id>` | `OPENAI_API_KEY` |
    | Any other LiteLLM provider | `<provider>/<model-id>` | The variable that provider documents |

    You can also choose a model for a single run with `--model provider/model`.
    A Claude or ChatGPT subscription login is not an API key: the native loop
    refuses it. A model with no usable key is refused before any request
    (`model.credential_missing`).

    To run on a local OpenAI-compatible server (`mlx_lm.server`, llama.cpp,
    vLLM, LM Studio) instead, with no key, add it as a model alias with
    `api_base` in `~/.agent/settings.yaml`; see
    [Use a local model](../harness/models.md#use-a-local-model).

!!! warning "Cost and data"
    Model calls can cost money or use your subscription's quota. The task text,
    and whatever the agent reads (file contents, command output), goes to the
    model provider. Don't start in a directory that holds secrets you don't
    want to share with that provider.

`garuda doctor` checks the whole setup at any time: configuration, the
harnesses your roles use and their logins, leases and worktrees.

## 4. Run a first task

Make a small practice repository, or `cd` to a project of your own:

```bash
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

=== "On a harness"

    ```bash
    garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
    ```

    You will see the role and model, the harness's tool calls, its answer and
    a closing line:

    ```text
    [garuda] role coder: claude (haiku · low)
    [lifecycle] started
    [tool] Terminal (execute, pending)
    [tool] Terminal completed
    - **What it is:** A small synchronous retry client (`client.py`) ...
    [usage] context 26847/1000000, cost $0.0040, model claude-haiku-5-5
    [lifecycle] completed end_turn
    session 0f70b271-...: completed (turn 1, 88 normalized events; the ACP result is not verified by Garuda)
    ```

    `permissions: smart` lets the harness edit files in the workspace and asks
    you before anything else. A read-only harness run (`--mode readonly`,
    `--no-edits`) needs a Docker image; see
    [Read-only external harnesses run in Docker](../workflows/roles.md#read-only-roles-run-in-docker).

=== "On the native loop"

    ```bash
    garuda run --mode readonly -t "Summarize this repository and identify its main entry points"
    ```

    You will see a line such as `[garuda] reasoning=<model> (...)` naming the
    model, the agent's live answer, and its final answer.
    `--mode readonly` blocks Garuda's file-writing tools and any shell command
    that isn't a plain inspection command. It is a guardrail with
    [known gaps](../harness/permissions.md#read-only-gaps), not a
    sandbox. To run untrusted code, use a
    [Docker workspace](../use-cases/change-code.md#run-untrusted-code-in-docker).

The exit status is `0` on success and non-zero if the run failed or was
refused. A refusal names a code such as `harness.logged_out` or
`role.model_unavailable` and what to do; see [If something goes
wrong](#if-something-goes-wrong).

## 5. Find the saved session

Every run is saved as a session:

```bash
garuda sessions
garuda sessions show latest
```

`garuda sessions` lists recent sessions with an ID prefix, name, state, queue
position, update time and task. `sessions show` prints one session in full:
its role and model, outcome, final message, reported usage and its
**verification**, which stays `unavailable` until a check you trust runs.
Add `--check "python -m pytest -q"` to a run to have Garuda run your tests
afterwards and record the result
([Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks)).

Sessions live under `~/.agent/sessions/<id>/`; set `GARUDA_SESSIONS_DIR` to
keep them elsewhere. `garuda web` shows the same sessions in a
[dashboard](web-dashboard.md).

## 6. Continue it

```bash
garuda run --resume latest -t "Which file holds the tests? Answer in one line."
```

`--resume` takes `latest` (this project's newest), a session name, a full ID,
or a unique prefix from `garuda sessions`. Garuda starts a new session linked
to the old one, so the original record is never overwritten. A native session
continues its saved conversation; a harness session continues from a brief of
the earlier one (`[garuda] resuming 0f70b271 on claude through a brief`).

## If something goes wrong

Work down this list; each step narrows the problem:

1. `garuda doctor` checks configuration, harness logins, leases and worktrees.
2. `garuda runtime inspect claude` (or your harness id) says whether the
   harness is installed, which version, and whether you are logged in.
3. `garuda config check --probe` validates `garuda.yaml` and asks each harness
   whether it offers your model, effort and mode.
4. `garuda sessions show latest` (or `garuda flow show latest` for a flow)
   shows what happened and the error code.
5. Look the code up in [Troubleshooting](../reference/troubleshooting.md).

## Next steps

<div class="grid cards" markdown>

-   :material-account-group: **Your first flow**

    ---

    Define roles and run a plan → build → review flow, then read and resume it.

    [:octicons-arrow-right-24: First flow](../workflows/first-flow.md)

-   :material-folder-play: **Runnable examples**

    ---

    Copy-paste configs: review loops, parallel reviewers, long runs, mixed
    harnesses, the SDK and the dashboard.

    [:octicons-arrow-right-24: Examples](../workflows/examples.md)

-   :material-tools: **The harness, page by page**

    ---

    Models, tools, permissions, workspaces, checks and sessions for one run.

    [:octicons-arrow-right-24: Harness](../harness/index.md)

-   :material-stairs: **Tutorials**

    ---

    Short recipes in seven levels, easy to hard.

    [:octicons-arrow-right-24: Tutorials](../use-cases/index.md)

-   :material-lightbulb-on-outline: **How Garuda works**

    ---

    Runtimes, workspaces, modes, and sessions in one page.

    [:octicons-arrow-right-24: Concepts](how-garuda-works.md)

</div>
