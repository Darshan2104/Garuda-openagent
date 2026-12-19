# The native harness

Run one coding agent with the native harness, Garuda's own agent: `garuda run` for one task, `garuda chat` to work turn by turn.

You give the native harness a task. It calls a model, runs the tools the
model asks for (read, edit, shell, search, web and more), screens every call
against your permissions, and keeps going until the work is done or a budget
runs out. Every run is saved as a session you can inspect, resume or fork.

This section covers the native harness on its own. Multi-agent workflows,
which run steps on Claude Code, Codex and
[others](../workflows/subscriptions.md#what-each-harness-supports) or on this
harness, are in [Workflows](../workflows/index.md).

## Before you start

- **Garuda installed.** `garuda --version` prints a version. If it does not,
  see [Install and first run](../guides/getting-started.md).
- **A project directory**, ideally a Git repository with a clean working tree,
  so you can review what a run changed with `git diff`. The steps below make
  a small practice repository.
- **Python with pytest** for the check in step 4, so that
  `python -m pytest -q` works in the project.
- **A model the harness can call**: see the next heading.

### What it needs

The native harness calls a model itself, so it needs one of:

- **A provider API key** in the environment, such as `OPENROUTER_API_KEY` (the
  default model is on OpenRouter), `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`. Any
  [LiteLLM](https://docs.litellm.ai/docs/providers) `provider/model` name works.
- **A local OpenAI-compatible model server**, configured as a model alias in
  `~/.agent/settings.yaml` ([Models and providers](models.md#use-a-local-model)).
  No key is needed.

Without either, Garuda refuses before any request is sent, with
`model.credential_missing` and the ways out.

!!! note "A subscription is not an API key"
    An external harness (Claude Code, Codex and
    [others](../workflows/subscriptions.md#what-each-harness-supports)) is
    different: it uses
    its own CLI login or subscription and its own tools, and Garuda drives it
    over ACP. To use a subscription you already pay for, go to
    [Use your subscriptions](../workflows/subscriptions.md). None of the pages
    in this section apply inside an external harness unless they say so.

## Your first ten minutes

<div class="gd-steps" markdown>

1.  **Set the model**

    Pick one. Both tabs leave you with a model that `garuda run` and
    `garuda chat` use by default.

    === "Provider API key"

        Export the key for the default model's provider:

        ```bash
        export OPENROUTER_API_KEY=...   # placeholder: use your own key
        ```

        To use another provider, export its key and name the model with
        `--model provider/model` ([Models and providers](models.md)).

    === "Local model server"

        Start your server (`mlx_lm.server`, llama.cpp's server, vLLM, LM
        Studio and others), then point an alias at it and make it the
        default:

        ```yaml title="~/.agent/settings.yaml"
        models:
          local:
            model: openai/MODEL_NAME          # openai/ = the OpenAI-compatible API
            api_base: http://127.0.0.1:8080/v1
        model_bindings:
          local:
            reasoning: local
        model_bindings_default: local
        ```

        Replace `MODEL_NAME` with the name your server serves. The model must
        support tool (function) calling.

2.  **Make a practice repository**

    ```bash
    garuda starter example reconnect ~/garuda-reconnect
    cd ~/garuda-reconnect
    ```

    This writes a small Python project in a new Git repository with one
    commit: a retry client (`client.py`) and its tests (`test_client.py`),
    which pass. You can also `cd` to a project of your own and change the
    tasks below to fit it.

3.  **Ask a read-only question about the repository**

    ```bash
    garuda run --mode readonly -t "Explain how this project is organized"
    ```

    The first line names the model and where that choice came from
    (`builtin`, `env`, `explicit`, `global` and so on). With the default
    model it reads:

    ```text title="What you should see"
    [garuda] reasoning=openrouter/deepseek/deepseek-v4-flash-0731 (builtin)
    ```

    The answer prints at the end. `--mode readonly` denies Garuda's write
    tools, so nothing in the project is edited.

4.  **Make one change, with a check you trust**

    ```bash
    git status   # start from a clean tree so you can review the diff
    garuda run --name add-status -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
    git diff
    ```

    `--check` is your own command. Garuda runs it after the session ends,
    and its result, not the agent's word, decides whether the work is
    verified:

    ```text title="What you should see"
    [garuda] verification: passed (user-request)
    ```

5.  **Look at the session**

    ```bash
    garuda sessions
    garuda sessions show add-status
    ```

    `garuda sessions` lists this project's recent runs. `garuda sessions show`
    prints one in full: state, outcome, verification, spend and more.

6.  **Resume it**

    ```bash
    garuda run --resume add-status -t "Also add a test that the status is disconnected after every attempt fails" --check "python -m pytest -q"
    ```

    The agent gets the earlier conversation back and continues in a new,
    linked session. Nothing in the first session is overwritten.

</div>

!!! tip "Prefer to steer turn by turn?"
    `garuda chat --workspace .` keeps the conversation open and asks you
    before risky actions. See [Run and chat](run-and-chat.md#garuda-chat).

## How a run works

Each turn goes around this loop. Select a box to open its page.

```mermaid
flowchart TD
  model["Model<br/>reads your task"] -- "asks for" --> tc["Tool call"]
  tc -- "screened by" --> perm{"Permissions"}
  perm -- "allowed" --> ws["Workspace<br/>runs the call"]
  ws -- "result" --> model
  perm -.->|"denied"| model
  model -- "finished" --> res["Your checks"]
  res -- "saved as" --> sess[("Session")]
  click model "models/" "Models and providers"
  click tc "tools/" "Built-in tools"
  click perm "permissions/" "Permissions"
  click ws "workspaces/" "Workspaces and sandboxes"
  click res "budgets-and-checks/" "Budgets and acceptance checks"
  click sess "sessions/" "Sessions"
```

1. The **model** reads the task and asks for a **tool call**: read a file,
   run a command, edit code.
2. The **permission screen** allows, asks about or denies the call. In
   `garuda run` nobody is there to answer, so an "ask" is a denial.
3. An allowed call runs in the **workspace**: your directory, a Docker
   container, a sandbox or a Git worktree.
4. The result goes back to the model, and the loop repeats until the model
   finishes or a budget runs out. Your `--check` commands then run.
5. Everything is recorded as a **session**.

A longer walk-through is in
[How the native harness runs a task](../how-it-works/native-harness-loop.md).

## Pages in this section

### Basics

<div class="grid cards" markdown>

-   :material-play-circle: **Run and chat**

    ---

    `garuda run` for one headless task, `garuda chat` for an interactive
    session, output and exit codes.

    [:octicons-arrow-right-24: Run and chat](run-and-chat.md)

-   :material-brain: **Models and providers**

    ---

    Pick the model: API keys, model aliases and local models.

    [:octicons-arrow-right-24: Models and providers](models.md)

-   :material-tune: **Modes**

    ---

    Run modes (`interactive`, `readonly`, `eval`, `rigorous`) and the
    packaged `build`, `plan` and `explore` agents.

    [:octicons-arrow-right-24: Modes](modes.md)

-   :material-history: **Sessions**

    ---

    Resume, fork, name, briefs, background runs and approvals.

    [:octicons-arrow-right-24: Sessions](sessions.md)

</div>

### Control

<div class="grid cards" markdown>

-   :material-shield-check: **Permissions**

    ---

    Permission modes, and allow, ask and deny rules for tools, paths and
    commands.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-cube-outline: **Workspaces and sandboxes**

    ---

    Local, tmux, Docker, remote, container and OS-sandbox workspaces, and
    Git worktrees.

    [:octicons-arrow-right-24: Workspaces and sandboxes](workspaces.md)

-   :material-check-decagram: **Budgets and acceptance checks**

    ---

    Turn, time, token and cost caps, and your own checks.

    [:octicons-arrow-right-24: Budgets and acceptance checks](budgets-and-checks.md)

</div>

### Customize

<div class="grid cards" markdown>

-   :material-file-document-outline: **Project instructions (AGENTS.md)**

    ---

    Standing instructions for every run in a project.

    [:octicons-arrow-right-24: Project instructions](project-instructions.md)

-   :material-robot: **Agent definitions**

    ---

    Your own agents: instructions, tools, permissions and limits.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md)

-   :material-book-open-variant: **Skills**

    ---

    Procedures the agent reads on demand.

    [:octicons-arrow-right-24: Skills](skills.md)

-   :material-server-network: **MCP servers**

    ---

    Tools, resources and prompts from MCP servers.

    [:octicons-arrow-right-24: MCP servers](mcp.md)

-   :material-hook: **Hooks and reminders**

    ---

    Shell hooks around tool calls, and conditional reminders.

    [:octicons-arrow-right-24: Hooks and reminders](hooks.md)

-   :material-language-python: **Custom Python tools**

    ---

    Write your own tools in Python.

    [:octicons-arrow-right-24: Custom Python tools](python-tools.md)

</div>

### Tools

<div class="grid cards" markdown>

-   :material-tools: **Built-in tools**

    ---

    Every tool the harness can give a model, and how to choose them.

    [:octicons-arrow-right-24: Built-in tools](tools.md)

-   :material-web: **Browser tool**

    ---

    Let an agent use your real browser through a local bridge.

    [:octicons-arrow-right-24: Browser tool](browser.md)

-   :material-code-braces: **Language servers and diagnostics**

    ---

    Code navigation through a language server, and post-edit checks.

    [:octicons-arrow-right-24: Language servers](language-servers.md)

</div>

### Advanced

<div class="grid cards" markdown>

-   :material-source-branch: **Subagents and editing workers**

    ---

    Delegate part of a task to a child agent or a cheaper model.

    [:octicons-arrow-right-24: Subagents](subagents.md)

-   :material-notebook-outline: **Memory notes**

    ---

    Notes the agent proposes and you accept.

    [:octicons-arrow-right-24: Memory notes](memory.md)

-   :material-layers-outline: **Context management**

    ---

    How long runs stay inside the context window.

    [:octicons-arrow-right-24: Context management](context.md)

</div>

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
settings from another path.

!!! warning "Files in a repository are untrusted"
    A repository's files can propose but cannot enable hooks, Python tools or
    new model endpoints. Only your global settings can. See
    [What a repository can and cannot do](project-instructions.md#what-a-repository-can-and-cannot-do).

## Harness or workflow?

Use the native harness alone when one agent with your API key (or a local
model) is enough. Use a workflow when you want several roles, other harnesses
such as Claude Code or Codex, or a checked plan-build-review loop. The two
combine: a workflow step can run on this harness. See
[Harness and workflows together](../guides/harness-and-workflows.md).

## Next steps

<div class="grid cards" markdown>

-   :material-play-circle: **Run and chat**

    ---

    Every option of the two commands you just used.

    [:octicons-arrow-right-24: Run and chat](run-and-chat.md)

-   :material-shield-check: **Permissions**

    ---

    Decide what the agent may do without asking.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-school: **Tutorial: change code**

    ---

    A guided task: fix a bug, verify it, and review the session.

    [:octicons-arrow-right-24: Change code](../use-cases/change-code.md)

-   :material-sitemap: **Workflows**

    ---

    Several roles and harnesses, on the subscriptions you already have.

    [:octicons-arrow-right-24: Workflows](../workflows/index.md)

</div>

More: [Explore safely](../use-cases/explore.md) ·
[Teach it your project](../use-cases/customize.md) ·
[CLI reference](../reference/cli.md) ·
[Configuration reference](../reference/configuration.md)
