# Choose your path

Pick the way of using Garuda that matches what you already have, and get the first command to run.

--8<-- "docs/_snippets/path-chooser.md"

## The short answer

Already decided on a workflow? Jump to
[Fixed steps or a dynamic team?](#fixed-steps-or-a-dynamic-team) Otherwise, find
what you have in the first column. Every path starts after
[installing Garuda](../guides/getting-started.md#1-install).

| What you have | What to use | First command | Page to read |
|---|---|---|---|
| A model provider API key (OpenRouter, Anthropic, OpenAI and others) | Native harness | `garuda run --mode readonly -t "Explain how this project is organized"` | [Native harness](../harness/index.md) |
| A local model server, and no account | Native harness with a local model | `garuda run --model local -t "Explain how this project is organized"` | [Use a local model](../harness/models.md#use-a-local-model) |
| A Claude Code subscription | A role on the `claude` harness | `garuda run --role coder -t "Fix the failing date parser test"` | [Use your subscriptions](../workflows/subscriptions.md) |
| A Codex (ChatGPT) subscription | A role on the `codex` harness | `garuda run --role coder -t "Fix the failing date parser test"` | [Use your subscriptions](../workflows/subscriptions.md) |
| Two or more subscriptions | A workflow: one harness per role | `garuda flow run plan-build-review -t "Add a /health endpoint, with a test"` | [Your first flow](../workflows/first-flow.md) |
| An API key or local model, and a subscription | Garuda's own agent as one role in a team | `garuda run --role scout -t "Where is the retry logic?"` | [Harness and workflows together](../guides/harness-and-workflows.md) |

Two words used on this page:

- A **harness** is the program that runs an agent. The **native harness** is
  Garuda's own. An **external harness** is another coding agent (Claude Code,
  Codex and others) that Garuda launches and drives with your login.
- A **role** is a name in `garuda.yaml` (such as `coder`) for one harness and
  one exact model. A **flow** runs several roles in order on one task.

```mermaid
flowchart TD
  q1{"Do you pay for a<br/>coding-agent subscription?"}
  q1 -- "no" --> q2{"Do you have a<br/>provider API key?"}
  q2 -- "yes" --> native["Native harness<br/>with an API key"]
  q2 -- "no" --> local["Native harness<br/>with a local model"]
  q1 -- "one" --> role["One role on<br/>that harness"]
  q1 -- "two or more" --> flow["A workflow:<br/>one harness per role"]
  role -- "also a key or<br/>a local model" --> both["Add a native role<br/>to the team"]
  flow -- "also a key or<br/>a local model" --> both
  click native "#i-have-an-api-key" "I have an API key"
  click local "#i-have-a-local-model" "I have a local model"
  click role "#i-have-a-claude-code-subscription" "I have a Claude Code subscription"
  click flow "#i-have-several-subscriptions" "I have several subscriptions"
  click both "#i-want-garudas-own-agent-inside-a-team" "Garuda's own agent inside a team"
```

## I have an API key

Use the **native harness**: Garuda's own agent calls your provider.

- **You need:** a key for any [LiteLLM provider](https://docs.litellm.ai/docs/providers).
  The built-in default model is on OpenRouter.
- **Smallest setup:** one environment variable. No config file.

```bash
export OPENROUTER_API_KEY=sk-or-...   # placeholder: use your own key
garuda run --mode readonly -t "Explain how this project is organized"
```

For another provider, export its key and name the model, for example
`garuda run --model anthropic/MODEL_ID -t "…"` with `ANTHROPIC_API_KEY` set.
`garuda chat` gives you the same agent turn by turn.

!!! note "A subscription login is not an API key"
    The native harness refuses a Claude or ChatGPT subscription login. A model
    with no usable key is refused before any request
    (`model.credential_missing`). To use a subscription, pick one of the
    subscription paths below.

[:octicons-arrow-right-24: Native harness](../harness/index.md) ·
[Models and providers](../harness/models.md)

## I have a local model

Use the **native harness** with a local server. No account and no key.

- **You need:** a server that speaks the OpenAI chat-completions API and
  supports tool calls (llama.cpp's `llama-server --jinja`, `mlx_lm.server`,
  LM Studio, vLLM).
- **Smallest setup:** one model alias in your user settings.

```yaml title="~/.agent/settings.yaml"
models:
  local:
    model: openai/MODEL_NAME          # the name your server reports
    api_base: http://127.0.0.1:8080/v1
    timeout_sec: 900
```

```bash
garuda run --model local -t "Explain how this project is organized"
```

To make it the default so you can leave out `--model local`, add the
`model_bindings` lines shown in
[Use a local model](../harness/models.md#use-a-local-model). Small models
answer slowly and make more mistakes.

[:octicons-arrow-right-24: Use a local model](../harness/models.md#use-a-local-model)

## I have a Claude Code subscription

Run a **role** on the `claude` harness. Garuda launches Claude Code with your
login. <span class="gd-pill gd-pill--brand">No API key</span>

- **You need:** Node.js 22+, Claude Code logged in, and its ACP adapter.
- **Smallest setup:** one role.

```bash
npm install -g @anthropic-ai/claude-code @agentclientprotocol/claude-agent-acp@0.110.1
claude auth login
garuda runtime inspect claude
```

```yaml title="~/.agent/garuda.yaml"
version: 1
defaults: {role: coder}
roles:
  coder: {harness: claude, model_id: sonnet, permissions: smart}
```

```bash
garuda config check --probe
garuda run --role coder -t "Fix the failing date parser test"
```

`model_id` is an exact Claude Code model id: `haiku`, `sonnet`, `opus`, or a
full id. `defaults.role` makes a plain `garuda run -t "…"` use this role too.
With one subscription you can still run a team: give the reviewer a different
model, as the [Quickstart](quickstart.md) does.

[:octicons-arrow-right-24: Use your subscriptions](../workflows/subscriptions.md) ·
[Vendor setup](../guides/external-harnesses.md#vendor-setup)

## I have a Codex subscription

Run a **role** on the `codex` harness. Garuda launches Codex with your ChatGPT
login. <span class="gd-pill gd-pill--brand">No API key</span>

- **You need:** Node.js 22+, the Codex CLI logged in, and its ACP adapter.
- **Smallest setup:** one role.

```bash
npm install -g @openai/codex @agentclientprotocol/codex-acp@2.9.0
codex login
garuda runtime inspect codex
```

```yaml title="~/.agent/garuda.yaml"
version: 1
defaults: {role: coder}
roles:
  coder: {harness: codex, model_id: gpt-6.2-sol, permissions: smart}
```

```bash
garuda config check --probe
garuda run --role coder -t "Fix the failing date parser test"
```

`model_id` is an exact Codex model id, used as written.
`garuda config check --probe` tells you whether the harness offers it.

[:octicons-arrow-right-24: Use your subscriptions](../workflows/subscriptions.md) ·
[Vendor setup](../guides/external-harnesses.md#vendor-setup)

## I have several subscriptions

Run a **workflow**: each role on a different harness, so one model checks
another's work.

- **You need:** each harness installed and logged in, as in the two sections
  above.
- **Smallest setup:** let `garuda init` write the roles and the flow.

```bash
garuda init --flows plan-build-review --model claude=sonnet --model codex=gpt-6.2-sol
garuda config check --probe
garuda flow run plan-build-review -t "Add a /health endpoint, with a test"
```

`garuda init` shows the file it proposes and asks before it writes
`~/.agent/garuda.yaml`. With these two models it puts the planner and the
reviewer on Claude Code and the coder on Codex, so the review is independent.
Run a flow in a Git checkout with at least one commit.

To write the roles and the flow yourself, start from this file. It is
smaller than what `garuda init` writes: three roles and no `scout`, the
reviewer on `opus` instead of `sonnet`, and one flow of its own named
`build-and-review` with one review round (`max_rounds: 1`) instead of the
packaged `plan-build-review` with two. Run it with
`garuda flow run build-and-review -t "…"`.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  planner:  {harness: claude, model_id: sonnet, permissions: smart, harness_mode: default}
  coder:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: auto
    approvals: {allow: ["python -m pytest*"]}   # tests the coder may run
  reviewer: {harness: claude, model_id: opus, permissions: smart, harness_mode: default}
flows:
  build-and-review:
    limits: {silence_min: 30}   # stop a step whose harness is silent for 30 minutes
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

`garuda config check` prints one `[advice]` line about the review step for
this file (`advice.edit_unchecked`). Advice never blocks a run.

??? question "Which other coding agents can be a harness?"
    Garuda ships seven external harnesses. Use the id in a role's `harness:`
    key.

    | Harness | Id | Model set by |
    |---|---|---|
    | Claude Code | `claude` | `model_id` in the role |
    | Codex | `codex` | `model_id` in the role |
    | OpenCode | `opencode` | OpenCode's own configuration |
    | Cursor Agent | `cursor` | Cursor's own configuration |
    | Pi | `pi` | Pi's own configuration |
    | Goose | `goose` | Goose's own configuration |
    | oh-my-pi | `omp` | omp's own configuration |

    Claude Code and Codex are the most complete: Garuda can set their model,
    effort and mode and check their login. OpenCode needs `permissions: auto`
    or `yolo`. Install steps and limits for each are in
    [Vendor setup](../guides/external-harnesses.md#vendor-setup).

[:octicons-arrow-right-24: Your first flow](../workflows/first-flow.md) ·
[Build your own workflow](../workflows/build-your-own.md) ·
[Packaged flows](../workflows/starters.md#packaged-flows)

## I want Garuda's own agent inside a team

Give one role `harness: native`. That role runs on Garuda's own agent, with
Garuda's tools, skills, MCP servers and permission checks, next to roles on
your subscriptions.

- **You need:** a provider API key or a local model for the native role, and
  a login for each external harness.
- **Smallest setup:** two roles.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  scout:  {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731,
           permissions: readonly, write_policy: no-edits}
  coder:  {harness: claude, model_id: sonnet, permissions: auto}
```

```bash
garuda run --role scout -t "Where is the retry logic? Do not edit any file."
garuda run --role coder -t "Add a retry limit to the client, with a test"
```

Use this when a step needs something only Garuda's own agent has, such as a
skill or an MCP server you configured in Garuda, or when you want a cheap API
model or a local model to read the code before a subscription model writes
it. A native role's `model_id` is a provider model string, or the name of a
local model alias such as `local`.

[:octicons-arrow-right-24: Harness and workflows together](../guides/harness-and-workflows.md) ·
[Roles](../workflows/roles.md#with-the-native-harness)

## Fixed steps or a dynamic team?

Once you use a workflow, there are two ways to shape it:

- **Fixed steps:** you write the steps, such as plan → build → review. They run in
  that order every time.
- **A dynamic team** (a **dynamic workflow**): you list the agents, and a lead
  agent splits the task and decides who does what. In `garuda.yaml` this is an
  `orchestrate` step.

| Your task | Use | Start at |
|---|---|---|
| Fits in one agent session | One agent, no workflow | `garuda run -t "…"` |
| You can write the steps down now | Fixed steps | [Your first flow](../workflows/first-flow.md), [Build your own workflow](../workflows/build-your-own.md) |
| Each part depends on the one before | Fixed steps | [Your first flow](../workflows/first-flow.md) |
| Splits into large, independent parts on different files, such as a feature, its tests and its docs | A dynamic team | [Build a dynamic workflow](../use-cases/dynamic-workflow.md) |
| You cannot tell the parts until an agent has looked | A dynamic team | [Find the cause, then fix it](../workflows/examples.md#find-and-fix-team) |

Not sure? Start with fixed steps. They cost less and are easier to predict: a
dynamic team costs about 3 to 10 times one agent
([Cost](../workflows/orchestrate.md#cost)). Dynamic workflows are also off until
you turn them on in your user settings.

[:octicons-arrow-right-24: Dynamic workflows](../workflows/orchestrate.md)

## Good to know

!!! warning "Cost and data"
    Model calls use your subscription quota or cost money. The task text and
    whatever the agent reads go to the model provider or harness vendor you
    chose.

!!! note "You can change your mind"
    The paths combine. Start with one role, add a second harness later, and
    put both in a flow when you want a review.

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Quickstart**

    ---

    The two main paths as numbered steps, with what you should see.

    [:octicons-arrow-right-24: Quickstart](quickstart.md)

-   :material-download: **Install**

    ---

    Every install option, and how to check that it worked.

    [:octicons-arrow-right-24: Install](../guides/getting-started.md)

-   :material-lightbulb-on-outline: **How Garuda works**

    ---

    What a runtime, a role, a flow and a session are.

    [:octicons-arrow-right-24: How Garuda works](../guides/how-garuda-works.md)

</div>
