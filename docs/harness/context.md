# Context management

See how the harness keeps a long task inside the model's context window, and which settings change that.

A long run produces more text than any model can hold: build logs, file
reads, dozens of turns. The harness keeps large tool output out of the
conversation, prunes old output, and summarizes history only when it must,
while keeping the goal and working state.

## When to use it

Usually never: the defaults work. Change them when:

- you run a local or unusual model whose window Garuda cannot look up;
- long runs lose track of earlier work, or summarize too often;
- tool output is too large or too small for your task.

## Quick example

```yaml title="~/.agent/agents/local-32k.yaml"
version: 1
extends: garuda/build
context:
  max_tokens: 32768            # the model's real context window
```

```bash
garuda run --agent local-32k -t "Fix the failing test"
```

Use this when your model is one Garuda cannot look up, such as a local model:
without it the harness assumes a 128,000-token window.

## How to use it

### Set the window

`context.max_tokens` is the context window. Unset, it comes from the model's
own metadata (LiteLLM's `max_input_tokens`), capped at 200,000 tokens (a
smaller window is used as is), or 128,000 when the model is unknown. A value
you set always wins and is not clamped. Each `budget` event records the window
and where it came from (`context_window_source`: `config`, `model` or
`default`).

With a derived window, the output reserve is capped so at least half the
window stays for the prompt: the 16k default would otherwise take half of a
32k local model.

### What happens as the window fills

```mermaid
flowchart LR
  s1["1. Large tool output<br/>stored, stub shown"] -->|"at 75% of<br/>prompt capacity"| s2["2. Old tool output<br/>pruned"]
  s2 -->|"free space below<br/>the threshold"| s3["3. History<br/>summarized"]
  s3 -->|"always kept"| s4["Task, recent turns,<br/>working-state card"]
```

1. **Large tool output is stored, not shown** (see below).
2. **Old tool output is pruned** at 75% of the prompt capacity, with no model
   call. Buffered output keeps its pointer, so it can still be read back.
3. **History is summarized** once free prompt space falls below a threshold:
   by default 7% of the prompt capacity (at least 2,000 tokens).

| Window | Prompt capacity | Prune at | Summarize when free below |
|---|---|---|---|
| 32k (derived) | 16k | 12k | 2k |
| 128k | 110k | 82.5k | 7.7k |
| 200k | 182k | 136.5k | 12.7k |

Summarizing is a late guard on purpose: cached prompts make a long context
cheap to carry, and a summary rewrites the whole cached history.

What survives a summary: the system prompt, the task, the recent turns, and
a **working-state card** built from what Garuda observed: the goal set with
`update_goal`, the `todo` list, files changed, checks run with their results,
and failures seen.

If the model's summary reply is cut off or empty, Garuda keeps any earlier
summary notes and adds a compact transcript of the dropped messages, so a
summary is never empty. If the provider still rejects a request as too long,
the harness compacts once more, harder (it keeps half the usual recent turns,
and a summary already written stays), and retries the request once.

### Large tool output

A tool result larger than `context.max_tool_output_bytes` (default 16,384
bytes) is saved in full to the session directory and replaced in the
conversation by a stub: the first and last lines plus a `buffer:<id>` pointer.
The agent reads back what it needs:

| Tool | Use |
|---|---|
| `buffer_grep` | Search a stored output for a regular expression |
| `buffer_slice` | Read a line range, or an exact character range |
| `buffer_list` | List stored outputs |
| `buffer_query` | Ask a helper model a question about a large output (extra model calls) |

The stub keeps both ends because the line that decides the next step (a
traceback, pytest's summary) is usually at the end. Buffers live on the host
even for Docker and remote workspaces. When context is tight, the inline
allowance shrinks toward `context.min_tool_output_bytes` (default 2,048).

### Settings

All in an [agent definition](agent-definitions.md#context-budget):

| Key | Default | Meaning |
|---|---|---|
| `context.max_tokens` | From model metadata | Context window |
| `context.summarize_when_free_below_tokens` | 7% of prompt capacity | Summarize once free tokens fall below this (older name: `summarize_after_tokens`; set one) |
| `context.reserved_output_tokens` | 16,000 (capped as above) | Window kept for the model's answer |
| `context.safety_margin_tokens` | 2,000 | Margin kept free |
| `context.max_tool_output_bytes`, `context.min_tool_output_bytes` | 16,384 / 2,048 | Inline tool output |
| `context.condenser` | `microcompact` | `microcompact` (prune first, summarize only when nothing is left to prune), `recent_window` (keep system, task and the last turns; no model call; lossy) or `summarizing` (always summarize and rebuild) |
| `context.request_preflight` | on | Check the request fits before sending |
| `context.adaptive_output` | on | Shrink inline tool output when context is tight |
| `context.working_state_card` | on | Keep the working-state card |
| `context.three_step_summary` | on | Use the three-step summarizer (`--no-three-step-summary` for one run) |

A threshold you set is checked against the real window at run time and clamped
to half the prompt capacity, with a warning.

### Keep the main context small

- Delegate reading-heavy questions to a [subagent](subagents.md): only its
  result comes back.
- Attach an earlier session's **brief** with `@name` instead of resuming its
  whole transcript ([Sessions](sessions.md#reuse-what-another-session-did-briefs)).
- Use `read_file` with `outline: true` on large Python files, and `grep` with
  `per_file_limit`, before reading bodies.
- Keep `AGENTS.md` short; move procedures into [skills](skills.md).

## Examples

### A local model with a 32k window

Use this for a small local model. Setting the real window stops the harness
assuming 128,000 tokens, and removing tools the task does not need leaves more
of the window for the work.

```yaml title="~/.agent/agents/local-32k.yaml"
version: 1
extends: garuda/build
context:
  max_tokens: 32768
tools:
  remove: [web_fetch, web_search, read_pdf, read_spreadsheet, image_read, tmux_exec, tmux_capture]
```

```bash
garuda agent check local-32k
garuda run --agent local-32k -t "Fix the failing test in tests/test_parser.py"
```

### Keep more of each tool result in the conversation

Use this when the agent keeps reading back buffered output for results that
are only a little over the limit, such as a medium-sized test log. It costs
context on every turn, so raise it only as far as you need.

```yaml title=".agent/agents/long-logs.yaml"
version: 1
extends: garuda/build
context:
  max_tool_output_bytes: 32768   # default 16384
```

```bash
garuda run --agent long-logs -t "Run the test suite and fix the first failure"
```

## In a workflow

Context management is internal to the native harness and applies to native
roles in a flow. Between workflow steps, Garuda passes a bounded handoff, not
transcripts. An external harness manages its own context. See
[Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "A summary loses detail"
    If a run keeps forgetting things, raise the window (when the model allows
    it) rather than lowering the threshold.

!!! warning "Above 200k costs more"
    Going above 200k is your explicit choice: a long run then carries every
    token on every call.

!!! note "Small windows fill fast"
    On a small window, the fixed prompt (system prompt and tool schemas, about
    6.6k tokens for `build`) can fill most of the capacity; a warning says so
    once past 75%. Trim tools with `tools.remove` or `preset: none`.

## Next steps

<div class="grid cards" markdown>

-   :material-robot: **Agent definitions**

    ---

    Every `context` field, with the budget arithmetic.

    [:octicons-arrow-right-24: Context budget](agent-definitions.md#context-budget)

-   :material-cog: **Models and providers**

    ---

    Point the harness at a local model, then set its window here.

    [:octicons-arrow-right-24: Models and providers](models.md)

-   :material-source-branch: **Subagents**

    ---

    Move reading-heavy work out of the main conversation.

    [:octicons-arrow-right-24: Subagents](subagents.md)

</div>

More: [How the harness manages context](../how-it-works/context.md) ·
[Configuration reference](../reference/configuration.md) ·
[CLI reference](../reference/cli.md#garuda-run) ·
[Search large trees without flooding the context](../use-cases/explore.md#search-large-trees-without-flooding-the-context)
