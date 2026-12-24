<!-- Interactive explainer "Which path is for me?".
     Embed it with the snippets include line for docs/_snippets/path-chooser.md.
     Its links start with ../ so embed it only on a page exactly one folder below
     docs/ (docs/overview/choose-your-path.md).
     Behaviour: docs/assets/javascripts/explainers.js. Styles: docs/assets/stylesheets/explainers.css.
     With scripts off, every recommendation is shown as a list. -->
<div class="gd-ex gd-path" data-gd-explainer="path-chooser" markdown>

<div class="gd-path__form" data-gd-controls hidden>
<fieldset>
<legend>What do you have? Tick all that apply.</legend>
<label><input type="checkbox" data-gd-have="key"> A provider API key (OpenRouter, Anthropic, OpenAI or another)</label>
<label><input type="checkbox" data-gd-have="local"> A local model server</label>
<label><input type="checkbox" data-gd-have="claude"> A Claude Code subscription</label>
<label><input type="checkbox" data-gd-have="codex"> A Codex subscription</label>
<label><input type="checkbox" data-gd-have="other"> Another coding agent: OpenCode, Cursor Agent, Goose, Pi or oh-my-pi</label>
</fieldset>
<fieldset>
<legend>What do you want?</legend>
<label><input type="radio" name="gd-path-want" data-gd-want="one" checked> One agent working on my task</label>
<label><input type="radio" name="gd-path-want" data-gd-want="team"> A team that plans, builds and reviews</label>
</fieldset>
</div>

<p class="gd-path__count" data-gd-count data-gd-template-none="Tick what you have to see where to start." data-gd-template-one="1 way to start:" data-gd-template-many="{n} ways to start:" aria-live="polite" hidden></p>

<div class="gd-path__results" markdown>

<div class="gd-path__card" data-gd-have="key" data-gd-want="one" markdown>

**One agent, with an API key: the native harness**

<span class="gd-pill">You have: a provider API key</span> <span class="gd-pill">You want: one agent</span>

- **Use:** Garuda's own harness. One model works with Garuda's tools, and Garuda screens every tool call.
- **Set up:** export your provider's key. With `OPENROUTER_API_KEY` the built-in default model works at once; for another provider also name the model with `--model`.
- **Read:** [Run and chat](../harness/run-and-chat.md) and [Models](../harness/models.md).

```bash
garuda run -t "Fix the failing date parser test"
```

</div>

<div class="gd-path__card" data-gd-have="local" data-gd-want="one" markdown>

**One agent, on a local model: the native harness**

<span class="gd-pill">You have: a local model server</span> <span class="gd-pill">You want: one agent</span>

- **Use:** Garuda's own harness, pointed at your server. Nothing is sent to a model provider.
- **Set up:** add the server as a model alias named `local` with `api_base` in `~/.agent/settings.yaml`. The server must speak the OpenAI chat API and the model must support tool calling.
- **Read:** [Use a local model](../harness/models.md#use-a-local-model).

```bash
garuda run --model local -t "Explain how this project is organized"
```

</div>

<div class="gd-path__card" data-gd-have="claude" data-gd-want="one" markdown>

**One agent, on Claude Code: a single role**

<span class="gd-pill gd-pill--brand">You have: a Claude Code subscription</span> <span class="gd-pill">You want: one agent</span>

- **Use:** one role on the `claude` harness. Garuda starts Claude Code with your own login and records the run. No API key.
- **Set up:** log in with the Claude Code CLI and install its ACP adapter, then add a role to `~/.agent/garuda.yaml`: `coder: {harness: claude, model_id: sonnet, permissions: smart}`.
- **Read:** [Connecting harnesses over ACP](../guides/external-harnesses.md#vendor-setup).

```bash
garuda runtime inspect claude
garuda run --role coder -t "Fix the failing date parser test"
```

</div>

<div class="gd-path__card" data-gd-have="codex" data-gd-want="one" markdown>

**One agent, on Codex: a single role**

<span class="gd-pill gd-pill--brand">You have: a Codex subscription</span> <span class="gd-pill">You want: one agent</span>

- **Use:** one role on the `codex` harness. Garuda starts Codex with your own login and records the run. No API key.
- **Set up:** log in with the Codex CLI and install its ACP adapter, then add a role to `~/.agent/garuda.yaml`: `coder: {harness: codex, model_id: gpt-6.2-sol, permissions: smart}`.
- **Read:** [Connecting harnesses over ACP](../guides/external-harnesses.md#vendor-setup).

```bash
garuda runtime inspect codex
garuda run --role coder -t "Fix the failing date parser test"
```

</div>

<div class="gd-path__card" data-gd-have="other" data-gd-want="one" markdown>

**One agent, on another coding agent: a single role**

<span class="gd-pill gd-pill--brand">You have: another coding agent</span> <span class="gd-pill">You want: one agent</span>

- **Use:** one role on that harness. The built-in harness names are `opencode`, `cursor`, `goose`, `pi` and `omp`.
- **Set up:** install the tool and log in with its own CLI, then add a role with that `harness` name to `~/.agent/garuda.yaml`: for OpenCode, `coder: {harness: opencode, permissions: auto}`. How much has been tested differs by harness, so read its notes first.
- **Read:** [Connecting harnesses over ACP](../guides/external-harnesses.md#vendor-setup).

```bash
garuda runtime inspect opencode
garuda run --role coder -t "Fix the failing date parser test"
```

</div>

<div class="gd-path__card" data-gd-have="claude" data-gd-want="team" markdown>

**A team, on Claude Code: a workflow**

<span class="gd-pill gd-pill--brand">You have: a Claude Code subscription</span> <span class="gd-pill">You want: a team</span>

- **Use:** a workflow. A planner, a coder and a reviewer run one after another on Claude Code. The reviewer gets a different model from the coder, so its review is independent.
- **Set up:** `garuda init` writes `~/.agent/garuda.yaml` after you agree; the second `--model` is the reviewer's. Add Codex by giving `--model claude=sonnet --model codex=gpt-6.2-sol` instead: Codex then builds and Claude Code reviews.
- **Read:** [Your first flow](../workflows/first-flow.md) and [Roles](../workflows/roles.md).

```bash
garuda init --flows plan-build-review --model claude=haiku --model claude=sonnet
garuda config check --probe
garuda flow run plan-build-review -t "Add a /health endpoint with a test"
```

</div>

<div class="gd-path__card" data-gd-have="codex" data-gd-want="team" markdown>

**A team, on Codex alone: a workflow**

<span class="gd-pill gd-pill--brand">You have: a Codex subscription</span> <span class="gd-pill">You want: a team</span>

- **Use:** a workflow whose planner, coder and reviewer all run on Codex, with a different model for the reviewer.
- **Set up:** first save the file in the **Codex** tab of [Your first flow](../workflows/first-flow.md) as `~/.agent/garuda.yaml`. On a machine with only Codex, `garuda init` proposes read-only roles that need a Docker image; that file does not.
- **Read:** [Your first flow](../workflows/first-flow.md) and [Roles](../workflows/roles.md).

```bash
garuda config check --probe
garuda flow run plan-build-review -t "Add a /health endpoint with a test"
```

</div>

<div class="gd-path__card" data-gd-have="other" data-gd-want="team" markdown>

**A team that includes another coding agent: a workflow**

<span class="gd-pill gd-pill--brand">You have: another coding agent</span> <span class="gd-pill">You want: a team</span>

- **Use:** a workflow in which that agent is the coder. Garuda cannot choose its model, so an independent review needs a second model source: Claude Code, Codex, an API key or a local model.
- **Set up:** save this as `~/.agent/garuda.yaml`. It uses OpenCode and the built-in default model, which needs `OPENROUTER_API_KEY`; change `harness` and `model_id` to what you have.
- **Read:** [Harness and workflows together](../guides/harness-and-workflows.md) and [Roles](../workflows/roles.md).

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  planner:
    harness: native
    model_id: openrouter/deepseek/deepseek-v4-flash-0731
    write_policy: no-edits
  coder:
    harness: opencode
    permissions: auto
  reviewer:
    harness: native
    model_id: openrouter/deepseek/deepseek-v4-flash-0731
    write_policy: no-edits
```

```bash
garuda config check
garuda flow run plan-build-review -t "Add a /health endpoint with a test"
```

</div>

<div class="gd-path__card" data-gd-have="key local" data-gd-want="team" markdown>

**A team, with an API key or a local model: a workflow of native roles**

<span class="gd-pill">You have: an API key or a local model</span> <span class="gd-pill">You want: a team</span>

- **Use:** a workflow whose roles use `harness: native`, so each step runs on Garuda's own harness. Native roles and subscription roles mix freely in one flow.
- **Set up:** `garuda init` writes the roles for the two models you name; the second is the reviewer's, and it must differ from the first. These two need `OPENROUTER_API_KEY`. For local models, name two aliases from `~/.agent/settings.yaml`. With a coding agent installed, `garuda init` uses that agent instead: write `harness: native` and a `model_id` for each role yourself.
- **Read:** [Harness and workflows together](../guides/harness-and-workflows.md) and [Roles](../workflows/roles.md).

```bash
garuda init --flows plan-build-review --model native=openrouter/deepseek/deepseek-v4-flash-0731 --model native=openrouter/minimax/minimax-m2.5
garuda config check
garuda flow run plan-build-review -t "Add a /health endpoint with a test"
```

</div>

<div class="gd-path__card gd-path__card--none" data-gd-have="" markdown>

**None of these yet?**

Garuda does not ship a model. You need at least one of the things above: a provider API key, a local model server, or a coding agent you are logged in to. [Install and first run](../guides/getting-started.md) shows how to get each one.

</div>

</div>

</div>
