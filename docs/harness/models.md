# Models and providers

Choose the model the native harness calls: a hosted model with an API key, or a model served on your own machine.

The harness calls models through
[LiteLLM](https://docs.litellm.ai/docs/providers), so any LiteLLM
`provider/model` name works, with that provider's API key in the environment,
as does any server that speaks the OpenAI chat-completions API.

## When to use it

- You want a different model for one run, or a new default for every run.
- You want to run on a model served on your own machine.
- You want a cheaper second model for read-only investigation.

## Quick example

Pick where the model runs. Each tab is a complete, working setup.

=== "Provider API key"

    Export the provider's key and name the model for one run:

    ```bash
    export ANTHROPIC_API_KEY=...   # placeholder: use your own key
    garuda run --model anthropic/MODEL_ID -t "Refactor utils.py into smaller functions"
    ```

    Replace `MODEL_ID` with the provider's model name. With only
    `OPENROUTER_API_KEY` set and no `--model`, the run uses the built-in
    default model on OpenRouter.

=== "Local model server"

    Start a server that speaks the OpenAI chat-completions API, then point an
    alias at it in your global settings and make it the default:

    ```yaml title="~/.agent/settings.yaml"
    models:
      local:
        model: openai/MODEL_NAME          # openai/ = the OpenAI-compatible API
        api_base: http://127.0.0.1:8080/v1
        timeout_sec: 900
    model_bindings:
      local:
        reasoning: local
    model_bindings_default: local
    ```

    ```bash
    garuda run -t "Explain how this project is organized"
    ```

    No key is needed. Replace `MODEL_NAME` with the name your server serves.

Check the `[garuda] reasoning=…` line Garuda prints at start: it names the
model and where the choice came from.

```text title="What you should see"
[garuda] reasoning=openrouter/deepseek/deepseek-v4-flash-0731 (builtin)
```

The word in brackets is the source: `explicit` (a model you named), `env` or
`legacy_env` (an environment variable), `route`, `profile`, `project` or
`global` (a model binding), or `builtin` (the default).

## How to use it

### API keys

Keys come from the environment, in the variable LiteLLM expects for that
provider. Garuda never stores a key in its settings: a model entry with an
`api_key` field is refused.

| Provider | Model name | Key |
|---|---|---|
| OpenRouter (the default) | `openrouter/<vendor>/<model>` | `OPENROUTER_API_KEY` |
| Anthropic | `anthropic/<model-id>` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai/<model-id>` | `OPENAI_API_KEY` |

### How the model is chosen

The harness has one **reasoning** model, which runs the loop and makes every
change. It is resolved in this order; the first match wins:

1. `--model` or `--reasoning-model` on the command line;
2. `GARUDA_REASONING_MODEL`, then the older `GARUDA_MODEL`;
3. model bindings: one chosen through the SDK's `model_binding`, then the
   agent definition's `model.binding`, the project's `model_binding`, then
   the default binding in your global settings;
4. the built-in default, `openrouter/deepseek/deepseek-v4-flash-0731`.

A model you name is used exactly, even when it is the built-in default's own
string: `--model openrouter/deepseek/deepseek-v4-flash-0731` beats your
bindings and `GARUDA_MODEL`, and with no `OPENROUTER_API_KEY` it is refused
rather than replaced by a local binding. Name no model to let the bindings
decide. The SDK (`SoftwareAgent`, `Conversation`), `garuda serve` and
`garuda web` (`--web-model`) follow the same rule: their model defaults to
unset (`None`), not to the built-in.

A model named by `--model`, a model environment variable, a role's `model_id`
or the dashboard chat resolves through the `models:` aliases of your global
`settings.yaml` (see below): an alias name uses that alias, and a provider
string equal to an alias's `model` uses that alias too, with its `api_base`,
`timeout_sec` and limits. Two aliases that send the same model string to
different `api_base` values are ambiguous, and the run is refused until you
name one alias.

### Name your models in settings

Define aliases and bindings in your global `~/.agent/settings.yaml`:

```yaml title="~/.agent/settings.yaml"
models:
  strong:
    model: anthropic/MODEL_ID
    reasoning_effort: high
  fast:
    model: openrouter/VENDOR/MODEL_ID
model_bindings:
  default:
    reasoning: strong
  quick:
    reasoning: fast
model_bindings_default: default
```

| Model field | Meaning |
|---|---|
| `model` | Required. The LiteLLM `provider/model` name |
| `api_base` | Endpoint URL, for a local or self-hosted server |
| `reasoning_effort` | `minimal`, `low`, `medium` or `high` extended thinking |
| `thinking_budget_tokens` | Thinking budget in tokens |
| `max_tokens` | Output token ceiling per call |
| `timeout_sec` | Per-request timeout (default 600) |
| `transport` | Only `litellm` |

Unknown fields are refused, and so are wrong-typed values: `max_tokens` and
`thinking_budget_tokens` are whole numbers, `timeout_sec` is a positive finite
number, and `api_base` and `reasoning_effort` are strings. A quoted number or a
`true` is not converted; the error names the file and the field.

A binding has a `reasoning` alias and an optional `collection` alias
([Subagents](subagents.md#a-cheaper-model-for-investigation)).
`model_bindings_default` names the binding used when nothing else picks one
(default `default`; with exactly one binding, that one).

An agent definition can pick a binding with `model.binding: quick`. A project
can pick one too, in `.agent/settings.yaml`, with `model_binding: quick`, but it
cannot define models, bindings or an `api_base`: a repository may choose among
the models you authorized, never send your code somewhere new.

### Use a local model

A local server that speaks the OpenAI chat-completions API (`mlx_lm.server`,
llama.cpp's server, vLLM, LM Studio and others) needs no provider key. Point
an alias at it with `api_base` in your global `~/.agent/settings.yaml` (a
project file may not set `api_base`) and make it the default binding:

```yaml title="~/.agent/settings.yaml"
models:
  local:
    model: openai/MODEL_NAME          # openai/ = the OpenAI-compatible API
    api_base: http://127.0.0.1:8080/v1
    timeout_sec: 900
model_bindings:
  local:
    reasoning: local
model_bindings_default: local
```

```bash
garuda run -t "Explain how this project is organized"
```

- `garuda run`, `garuda chat`, native roles, the SDK and dashboard chat then
  call that endpoint. You do not need to export `OPENAI_API_BASE` or
  `OPENAI_API_KEY`: when the provider's key variable is unset, Garuda sends a
  fixed placeholder key to the alias's own endpoint, which a local server
  ignores.
- Without the `model_bindings` default, select the alias by name:
  `--model local`, a role's `model_id: local` (or the alias's own `openai/…`
  string), or **local** in the dashboard's Chat model picker.
- The model must support tool (function) calling: every action the harness
  takes is a tool call.
- **Ollama** has no setting of its own in Garuda. Use the address of its
  OpenAI-compatible API, by default `api_base: http://127.0.0.1:11434/v1`,
  with `model: openai/` and the model's Ollama name.
- Garuda takes the context window from LiteLLM's model metadata. A local model
  is usually unknown there, so the harness assumes 128,000 tokens. Set the real
  window in an agent definition with `context.max_tokens` ([Context
  management](context.md#set-the-window)).
- Small models tend to repeat failing calls; the
  [repeated-failure guard](budgets-and-checks.md#stop-a-run-repeating-the-same-failing-call)
  stops that.

### Credentials

Before any request, Garuda checks that the selected native model can be
called: its provider's key variable is set (`OPENROUTER_API_KEY` for the
default model, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and so on), or its alias
names an `api_base`. Otherwise every entry point refuses with
`model.credential_missing`, naming the missing variable and the ways out: set
the key, configure a local model alias as above, or run a Claude or Codex role
from Starters or Flows. No request is sent.

- A provider outside Garuda's key table (for example Bedrock or Vertex, which
  use cloud credentials) is not checked.
- A subscription login is never a native harness credential: models on LiteLLM's
  `chatgpt/` and `github_copilot/` providers are refused.

### Thinking and output settings for one run

```bash
garuda run --reasoning-effort high -t "Find the race condition in the job queue"
garuda run --thinking-budget 8000 --model anthropic/MODEL_ID -t "Review the locking in db.py"
```

`--reasoning-effort minimal|low|medium|high` turns on extended thinking across
providers. `--thinking-budget TOKENS` sets an Anthropic thinking budget. An
agent definition sets the same with `model.effort`,
`model.thinking_budget_tokens` and `model.max_output_tokens`.

### Environment variables

| Variable | Purpose |
|---|---|
| `GARUDA_REASONING_MODEL` | Reasoning model; beats `GARUDA_MODEL` |
| `GARUDA_MODEL` | Older name for the reasoning model |
| `GARUDA_COLLECTION_MODEL` | Collection model, used only when collection is enabled |
| `GARUDA_GLOBAL_SETTINGS` | Read global settings from this path instead of `~/.agent/settings.yaml` |
| `GARUDA_MODEL_MAX_CONCURRENCY` | Cap on concurrent model calls per provider |
| `GARUDA_TOKEN_PRICES` | Price overrides, for reproducible cost figures in reports. They do not feed the `--max-run-cost-usd` cap, which counts provider-reported cost only. A key matches the full model id or its trailing `/` segments: `minimax-m2.5` covers `openrouter/minimax/minimax-m2.5` but not `minimax-m2.5-turbo` |

## Examples

### A strong default and a cheap model for quick questions

Use this when most work needs your best model but simple questions do not.
Define both once, then pick the cheap one by alias for a single run.

```yaml title="~/.agent/settings.yaml"
models:
  strong:
    model: anthropic/MODEL_ID
    reasoning_effort: high
  fast:
    model: openrouter/VENDOR/MODEL_ID
model_bindings:
  default:
    reasoning: strong
model_bindings_default: default
```

```bash
garuda run -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
garuda run --model fast --mode readonly -t "Where is the retry limit configured?"
```

### One model for a whole shell session

Use an environment variable when you want every run in this terminal on one
model without editing settings.

```bash
export GARUDA_REASONING_MODEL=openai/MODEL_ID
export OPENAI_API_KEY=...   # placeholder: use your own key
garuda run -t "Add type hints to src/calc/__init__.py"
```

### A local model with a small context window

Use this for a model served on your machine whose window is smaller than
the 128,000 tokens Garuda assumes for an unknown model. The alias comes from
[Use a local model](#use-a-local-model); the agent definition states the real
window.

```yaml title="~/.agent/agents/local-32k.yaml"
version: 1
extends: garuda/build
context:
  max_tokens: 32768            # the model's real context window
```

```bash
garuda run --model local --agent local-32k -t "Fix the failing test"
```

## In a workflow

A role with `harness: native` names its model with `model_id`: an alias name
or a provider string, resolved through your aliases as described above, so a
role can use a local model. An
external harness picks its model through its own login and options, not
through these settings. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "Task text and tool results go to the model provider"
    Whatever model you pick, the task and the content of the files and
    command output the agent reads are sent to that model's endpoint. A
    project file cannot add an endpoint: only your global settings can set
    `api_base`.

!!! note "Other limits"
    - The provider credential must match the model's provider prefix; a
      missing one is refused before any request (`model.credential_missing`).
    - Garuda does not guess prices it does not know: cost is reported as
      unknown, never zero ([Budgets](budgets-and-checks.md#cap-tokens-and-cost)).
    - Project settings that name an unknown binding, or try to define models
      or an endpoint, refuse the run with a configuration error.

## Next steps

<div class="grid cards" markdown>

-   :material-play-circle: **Run and chat**

    ---

    Use the model you set up for one task or a conversation.

    [:octicons-arrow-right-24: Run and chat](run-and-chat.md)

-   :material-layers-outline: **Context management**

    ---

    Set the real context window of a local model.

    [:octicons-arrow-right-24: Context management](context.md)

-   :material-source-branch: **Subagents**

    ---

    Add a cheaper second model for read-only investigation.

    [:octicons-arrow-right-24: Subagents](subagents.md)

-   :material-check-decagram: **Budgets and checks**

    ---

    Cap tokens and cost for the model you chose.

    [:octicons-arrow-right-24: Budgets and acceptance checks](budgets-and-checks.md)

</div>

More: [CLI reference: `garuda run`](../reference/cli.md#garuda-run) ·
[Configuration reference](../reference/configuration.md#keys-that-belong-in-settingsyaml) ·
[Change code: use a different model](../use-cases/change-code.md#use-a-different-model-for-one-run) ·
[Agent definitions](agent-definitions.md)
