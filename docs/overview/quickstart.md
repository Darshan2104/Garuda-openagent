# Quick start

Get from nothing to a planner, coder and reviewer working on a real task in
about ten minutes. Garuda has two parts, and this page touches both: the
**harness** runs one agent on one task, and **workflows** chain roles on
Claude Code, Codex or the native loop into flows
([Harness and workflows](../guides/harness-and-workflows.md)). This page is
the short path; [Install and first run](../guides/getting-started.md) explains
each step in full.

!!! info "Before you start"
    Python 3.12+, Git, and macOS or Linux (on Windows, use WSL 2). Plus one of:
    a Claude Code or Codex login (Node.js 22+), a model provider API key, or a
    local OpenAI-compatible model server.
    Model calls use your subscription quota or cost money.

## 1. Install Garuda

=== "uv"

    ```bash
    uv tool install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --help
    ```

=== "pipx"

    ```bash
    pipx install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --help
    ```

=== "From a checkout"

    ```bash
    git clone https://github.com/Darshan2104/Garuda-openagent.git && cd Garuda-openagent
    python3.12 -m venv .venv && source .venv/bin/activate
    python -m pip install -e .
    garuda --help
    ```

The first two put a `garuda` command on your PATH in its own environment, with
nothing to clone or activate. Use a checkout to change Garuda itself.

## 2. Connect a model

=== "Claude Code"

    ```bash
    npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
    claude auth login
    garuda init --flows plan-build-review --model claude=haiku --model claude=sonnet --yes
    garuda runtime inspect claude
    garuda config check --probe
    ```

    `garuda init` writes `~/.agent/garuda.yaml`: a planner and a coder on
    `haiku`, an independent reviewer on `sonnet` (the second `--model`), and
    the packaged flows that use them, with `coder` as the default role. Run it
    without `--yes` to read the proposal first. Garuda never reads your login;
    it only launches the adapter that uses it.

=== "Codex"

    Install and log in to Codex as in
    [Vendor setup](../guides/external-harnesses.md#vendor-setup), then create
    `~/.agent/garuda.yaml`:

    ```yaml
    version: 1
    defaults: {role: coder}
    roles:
      coder: {harness: codex, model_id: gpt-6.2-sol, permissions: smart}
    ```

    ```bash
    garuda runtime inspect codex
    garuda config check --probe
    ```

=== "API key (native loop)"

    ```bash
    export OPENROUTER_API_KEY=sk-or-...   # placeholder: use your own key
    ```

    This runs Garuda's own agent loop. The default model is DeepSeek through
    OpenRouter; pick another with `--model provider/model` or `GARUDA_MODEL`
    ([providers](../guides/getting-started.md#3-connect-a-model)).

=== "Local model (no account)"

    Start any server that speaks the OpenAI chat-completions API and supports
    tool calls (llama.cpp's `llama-server --jinja`, `mlx_lm.server`, LM Studio,
    vLLM), then point Garuda at it:

    ```yaml
    # ~/.agent/settings.yaml
    models:
      local:
        model: openai/MODEL_NAME          # the name your server reports
        api_base: http://127.0.0.1:8080/v1
        timeout_sec: 900
    model_bindings:
      local:
        reasoning: local
    model_bindings_default: local
    ```

    No key and no login: this also runs Garuda's own agent loop, against your
    own server. Small models answer slowly and make more mistakes;
    see [Use a local model](../harness/models.md#use-a-local-model).

## 3. Run one task (the harness or a single role)

```bash
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
garuda sessions show latest
```

The run prints the role and model, the agent's tool calls and its answer, and
saves a session. With a Claude Code or Codex login, the task runs as your
default role on that harness; with an API key or a local model it runs on
Garuda's native harness, and you add `--mode readonly` to the run. See
[Harness](../harness/index.md) and [Sessions](../harness/sessions.md).

## 4. Run a plan → build → review flow (workflows)

The roles and the flow came from `garuda init` in step 2 (Claude Code). Run
them on the practice repository:

```bash
cd ~/garuda-reconnect
garuda flow run plan-build-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "uvx pytest -q"
garuda flow show latest
```

`--check` is the command that decides whether the work is done; `uvx pytest`
runs the example's tests without installing anything (from a checkout, use
`python -m pytest -q`). The
[plan-build-review example](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples/plan-build-review)
is a three-role configuration as a file you can copy and edit.

You will see each step finish (`plan`, `build`, `review`), the reviewer's
verdict, and `verification: passed` when your tests pass.
See [Run, watch and resume](../workflows/run-watch-resume.md) and
[Checked flows](../workflows/checked-flows.md).

!!! note "Linux for flow checks"
    `--check` on a flow needs Linux. On macOS, leave it out and run your tests
    yourself after the flow.

## 5. Look at it in the browser

```bash
garuda web --allow-workspace .
```

The dashboard shows sessions, flows, approvals, usage and setup diagnostics
([Web dashboard](../guides/web-dashboard.md)).

## Next steps

- [Your first flow](../workflows/first-flow.md): the flow above, line by line,
  and how to resume and verify it.
- [Workflows](../workflows/index.md): roles, flows, checks, long steps and
  recovery.
- [Harness](../harness/index.md): models, tools, permissions, workspaces and
  sessions for a single agent.
- [Workflow configuration](../workflows/configuration.md): put your own models
  in your roles.
- [More features](../features/index.md): routing, usage and limits, the HTTP
  server, CI and diagnostics.
- [Tutorials](../use-cases/index.md): seven levels, easy to hard.
- [FAQs](faq.md) and [Troubleshooting](../reference/troubleshooting.md) if
  something goes wrong.
