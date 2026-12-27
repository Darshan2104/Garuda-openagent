# Quickstart

Install Garuda and run your first task in about five minutes, on Garuda's own agent or on the coding-agent subscriptions you already pay for.

!!! info "Before you start"
    Python 3.12+, Git, and macOS or Linux (on Windows, use WSL 2). Plus one of:
    a model provider API key, a local OpenAI-compatible model server, or a
    Claude Code or Codex login (these need Node.js 22+).
    For the test check, pytest in the Python you use for the project, so that
    `python -m pytest -q` works there.
    Model calls use your subscription quota or cost money.

## 1. Install Garuda

=== "uv tool"

    ```bash
    uv tool install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --version
    ```

=== "pipx"

    ```bash
    pipx install git+https://github.com/Darshan2104/Garuda-openagent
    garuda --version
    ```

Both put a `garuda` command on your PATH in its own environment, with nothing
to clone or activate. `garuda --version` prints the installed version. To
install from a checkout instead, see
[Install](../guides/getting-started.md#1-install).

## 2. Pick your path { #2-connect-a-model }

Garuda has two parts, and each has its own short path. Pick the tab that
matches what you have. Not sure? [Choose your path](choose-your-path.md).

=== "Native harness"

    Garuda's own agent works on your task. You need a provider API key or a
    local model.

    <div class="gd-steps" markdown>

    1.  **Give Garuda a model**

        With an API key (the built-in default model is DeepSeek through
        [OpenRouter](https://openrouter.ai/)):

        ```bash
        export OPENROUTER_API_KEY=sk-or-...   # placeholder: use your own key
        ```

        Pick another model with `--model provider/model` or `GARUDA_MODEL`
        ([providers](../guides/getting-started.md#3-connect-a-model)).

        ??? note "No account? Use a local model instead"

            Start any server that speaks the OpenAI chat-completions API and
            supports tool calls (llama.cpp's `llama-server --jinja`,
            `mlx_lm.server`, LM Studio, vLLM), then point Garuda at it:

            ```yaml title="~/.agent/settings.yaml"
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

            No key and no login. Small models answer slowly and make more
            mistakes; see [Use a local model](../harness/models.md#use-a-local-model).

    2.  **Make a practice repository**

        ```bash
        garuda starter example reconnect ~/garuda-reconnect
        cd ~/garuda-reconnect
        ```

        This writes a small Python project with tests. You can also `cd` to a
        project of your own.

    3.  **Run one task**

        ```bash
        garuda run --mode readonly -t "Summarize this repository in three short bullet points."
        ```

        You should see a first line that starts with `[garuda] reasoning=` and
        names the model, then the agent's tool calls, then its answer.
        `--mode readonly` blocks file edits, so this run is safe to try.

    4.  **Look at what was saved**

        ```bash
        garuda sessions show latest
        ```

        Every run is saved as a session: its model, outcome, final message and
        usage.

    </div>

    Ready to let it change code? Stay in the practice repository, drop
    `--mode readonly` and add your tests as a check:

    ```bash
    garuda run -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
    ```

    Garuda runs the check after the agent finishes and prints
    `[garuda] verification: passed (user-request)` only when the tests pass.

=== "Workflows on your subscriptions"

    A planner, a coder and a reviewer work as a team on Claude Code and
    Codex, using their own logins. <span class="gd-pill gd-pill--brand">No API key</span>

    <div class="gd-steps" markdown>

    1.  **Log in to your coding agents**

        Install [Node.js 22+](https://nodejs.org/en/download), then set up
        one or both:

        === "Claude Code"

            ```bash
            npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
            claude auth login
            garuda runtime inspect claude
            ```

        === "Codex"

            ```bash
            npm install -g @openai/codex @agentclientprotocol/codex-acp@2.9.0
            codex login
            garuda runtime inspect codex
            ```

        `runtime inspect` should say `available`, `auth: authenticated` and
        `logged in`. Garuda never reads your login; it only launches the
        vendor's adapter, which uses it.

    2.  **Let Garuda write the roles**

        With both logins, Claude Code plans and reviews and Codex builds:

        ```bash
        garuda init --flows plan-build-review --model claude=sonnet --model codex=gpt-6.2-sol --yes
        ```

        ```text title="What you should see"
        [garuda] proposed /home/you/.agent/garuda.yaml:
          harnesses found: claude, codex
          flows: plan-build-review
          role scout: claude, model sonnet
          role planner: claude, model sonnet
          role coder: codex, model gpt-6.2-sol
          role reviewer: claude, model sonnet
          independent review: reviewer runs as claude · sonnet; coder as codex · gpt-6.2-sol
          ...
        ```

        With only Claude Code, give two models, and the reviewer gets the
        second one:

        ```bash
        garuda init --flows plan-build-review --model claude=haiku --model claude=sonnet --yes
        ```

        !!! note "Only Codex?"
            Both commands above need Claude Code. Without it, `garuda init`
            stops with `init.model_unused`, and a Codex-only `garuda init`
            proposes read-only roles that need a Docker image. Save the
            hand-written file from the Codex tab of
            [Your first flow](../workflows/first-flow.md) instead,
            then go on with step 3.

        `garuda init` writes `~/.agent/garuda.yaml`: the roles, the packaged
        flows that use them, and `coder` as the default role. Run it without
        `--yes` to read the proposal first.

    3.  **Check the setup**

        ```bash
        garuda config check --probe
        ```

        This starts each harness once, without a prompt, and prints one
        `[ok]` line for each role whose model the harness really offers.

        About 20 `[advice]` lines follow. They suggest improvements to the
        flows `garuda init` just wrote, mostly a limit on how long a step may
        stay silent. They are not errors, and you can go on without changing
        anything.

    4.  **Run a plan → build → review flow**

        ```bash
        garuda starter example reconnect ~/garuda-reconnect
        cd ~/garuda-reconnect
        garuda flow run plan-build-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
        ```

        ```text title="What you should see"
        [garuda] plan (attempt 1): done
        [garuda] build (attempt 1): done
        [garuda] review (attempt 1): done
        [garuda] review_approved after 1 round(s) (a review, not verification)
        [garuda] verification: unavailable
        {"flow_session": "a7760714-…", "state": "completed"}
        ```

    5.  **Read the result**

        ```bash
        garuda flow show latest
        git diff
        ```

        `flow show` lists each step attempt with its state, outputs and harness.
        `git diff` shows the change the coder made.

    </div>

    !!! note "Verify with your tests"
        Add `--check "python -m pytest -q"` to `garuda flow run` and the flow ends
        with `verification: passed` only when the tests pass. `--check` on a
        flow needs Linux. On macOS, leave it out and run your tests yourself
        after the flow.

## 3. Look at it in the browser

```bash
garuda web --allow-workspace .
```

The dashboard opens on **Home**: what needs you, what is running and what
finished. **Activity** lists every run, **Usage** shows tokens and cost, and
**Connections** shows your logins ([Web dashboard](../guides/web-dashboard.md)).

## What just happened

Garuda took your task and gave it to an agent: its own on the native harness,
or one per step on your subscriptions. It recorded every run as a session, so
you can inspect, resume or continue it later. The result counts as *verified*
only when a check you trust passes; a review or the agent's own claim is not
enough.

!!! tip "One task on a subscription, without a flow"
    After `garuda init`, a plain `garuda run -t "…"` runs as your default
    role (`coder`) on its harness. Use `garuda run --role reviewer -t "…"` to
    pick another role.

## Next steps

<div class="grid cards" markdown>

-   :material-account-group: **Your first flow**

    ---

    The flow above, line by line, and how to resume and verify it.

    [:octicons-arrow-right-24: Your first flow](../workflows/first-flow.md)

-   :material-pencil-ruler: **Build your own workflow**

    ---

    Your own roles, steps, review rounds and checks in `garuda.yaml`.

    [:octicons-arrow-right-24: Build your own workflow](../workflows/build-your-own.md)

-   :material-robot: **Native harness**

    ---

    Models, tools, permissions, workspaces and sessions for a single agent.

    [:octicons-arrow-right-24: Native harness](../harness/index.md)

-   :material-download: **Install, step by step**

    ---

    Every install option, every provider, and what to do when a step fails.

    [:octicons-arrow-right-24: Install](../guides/getting-started.md)

</div>

Later, when a task is too big for one agent, a lead agent can split it between
several: [Build a dynamic workflow](../use-cases/dynamic-workflow.md).

More: [Tutorials](../use-cases/index.md) in seven levels,
[Features](../features/index.md), the [FAQ](faq.md) and
[Troubleshooting](../reference/troubleshooting.md) if something goes wrong.
