# Models and providers

Choose the model the harness uses, including local models. The harness calls
models through [LiteLLM](https://docs.litellm.ai/docs/providers), so any
LiteLLM `provider/model` name works, with that provider's API key in the
environment, as does any server that speaks the OpenAI chat-completions API.

## When to use it

- You want a different model for one run, or a new default for every run.
- You want to run on a model served on your own machine.
- You want a cheaper second model for read-only investigation.

## Quick example

```bash
export ANTHROPIC_API_KEY=...   # placeholder: use your own key
garuda run --model anthropic/MODEL_ID -t "Refactor utils.py into smaller functions"
```

Replace `MODEL_ID` with the provider's model name. Check the
`[garuda] reasoning=…` line Garuda prints at start: it names the model and
where the choice came from.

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

### Name your models in settings

Define aliases and bindings in your global `~/.agent/settings.yaml`:

```yaml
# ~/.agent/settings.yaml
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

Unknown fields are refused. A binding has a `reasoning` alias and an optional
`collection` alias ([Subagents](subagents.md#a-cheaper-model-for-investigation)).
`model_bindings_default` names the binding used when nothing else picks one
(default `default`; with exactly one binding, that one).

An agent definition can pick a binding with `model.binding: quick`. A project
can pick one too, in `.agent/settings.yaml`, with `model_binding: quick`, but it
cannot define models, bindings or an `api_base`: a repository may choose among
the models you authorized, never send your code somewhere new.

### Use a local model

Run any server that offers the OpenAI chat-completions API on your machine,
then name it as an alias with LiteLLM's `openai/` prefix and an `api_base`:

```yaml
# ~/.agent/settings.yaml
models:
  local:
    model: openai/MODEL_NAME          # the name your server serves
    api_base: http://127.0.0.1:8080/v1
model_bindings:
  local:
    reasoning: local
model_bindings_default: local
```

```bash
export OPENAI_API_KEY=placeholder   # LiteLLM's OpenAI client needs a value; a local server may ignore it
garuda run -t "Explain how this project is organized"
```

- The alias's `api_base` applies only when the model comes from a binding.
  A model named with `--model` or `GARUDA_MODEL` (or a role's `model_id` in a
  `garuda.yaml`) is a bare name without your alias settings, so LiteLLM sends
  it to its default endpoint. In that case set the endpoint in LiteLLM's
  environment variable instead: `export OPENAI_API_BASE=http://127.0.0.1:8080/v1`.
- The model must support tool (function) calling: every action the harness
  takes is a tool call.
- Garuda takes the context window from LiteLLM's model metadata. A local model
  is usually unknown there, so the harness assumes 128,000 tokens. Set the real
  window in an agent definition with `context.max_tokens` ([Context
  management](context.md#set-the-window)).
- Small models tend to repeat failing calls; the
  [repeated-failure guard](budgets-and-checks.md#stop-a-run-repeating-the-same-failing-call)
  stops that.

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
| `GARUDA_TOKEN_PRICES` | Price overrides, for reproducible cost figures |

## In a workflow

A role with `harness: native` names its model with `model_id`, which is used
exactly as written (the local-model note about `api_base` above applies). An
external harness picks its model through its own login and options, not
through these settings. See [Workflows](../workflows/index.md).

## Limits and gotchas

- The provider credential must match the model's provider prefix.
- Garuda does not guess prices it does not know: cost is reported as unknown,
  never zero ([Budgets](budgets-and-checks.md#cap-tokens-and-cost)).
- Project settings that name an unknown binding, or try to define models or an
  endpoint, refuse the run with a configuration error.

## See also

- [CLI reference: `garuda run`](../reference/cli.md#garuda-run),
  [Configuration reference](../reference/configuration.md#keys-that-belong-in-settingsyaml)
- [Change code: use a different model](../use-cases/change-code.md#use-a-different-model-for-one-run)
- [Subagents](subagents.md), [Context management](context.md),
  [Agent definitions](agent-definitions.md)
