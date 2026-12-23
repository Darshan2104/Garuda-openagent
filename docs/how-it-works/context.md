# How the harness manages context

What the model sees on each call, how Garuda measures it, and what happens when the window starts to fill.

```mermaid
flowchart TD
  result["A tool returns a result"] --> fits{"Within the byte budget?"}
  fits -- "no" --> spill["Full output goes to the session buffer; a preview and a pointer go into the context"]
  fits -- "yes: goes in whole" --> check{"Before each model call: is the window 75% full?"}
  spill --> check
  check -- "no" --> send["Send the request"]
  check -- "yes" --> old{"Old tool output left to prune?"}
  old -- "yes" --> prune["Prune it in place, with no model call"]
  old -- "no" --> low{"Free tokens below the summarise threshold?"}
  low -- "no" --> send
  low -- "yes" --> summ["Summarise older turns and archive what was dropped"]
  prune --> card["Pin the working-state card back"]
  summ --> card
  card --> send
  click spill "../../harness/context/" "Context: large tool output"
  click summ "../../harness/context/" "Context: what happens as the window fills"
  click card "../../harness/memory/" "Memory"
```

## In one paragraph

Every model call carries the whole conversation so far, and the model's window is limited. Garuda keeps a running estimate of how full the window is. It keeps each tool result small: output over its byte budget is stored on disk, and the model gets a preview and a pointer. When the window is about three quarters full, Garuda first shortens old tool output, which costs nothing. Only when that is not enough does it ask a model to summarise older turns. The dropped messages are archived, and a short card with the goal, todos and changed files is pinned back so the run keeps its bearings.

**In brief**

- The *context* is the list of messages sent on every model call: the system prompt, your task, the model's own turns, tool results and short harness notes. Tool schemas are sent too and count against the same window.
- Garuda keeps its own running estimate of how many tokens the next request will carry, corrected by the provider's figures when they arrive.
- Each tool result gets a byte budget that shrinks as the window fills. Output over budget is stored on disk in the session buffer, and a short preview with a retrieval pointer goes into the context instead.
- When the window gets tight, Garuda first prunes old tool output in place (no model call). Only when nothing is left to prune does it summarise. Dropped history is archived, not destroyed.
- A small *working-state card* (goal, todos, criteria, files changed, checks run) is rebuilt from the harness's own records and pinned back after every compaction.

The code lives in `garuda/context/`: `manager.py` holds the conversation, `window.py` sizes it, `shaper.py` truncates single results, `condenser.py` and `summarizer.py` compact, `state_card.py` and `pack.py` carry durable facts. The session buffer is `garuda/core/buffer.py`.

## What goes in the window

When a run starts, `prepare_run` (`garuda/core/run_state.py`) seeds the context with exactly two messages: the system prompt and the task. Everything after that is appended as the run goes:

- an assistant message for each model response, with its tool calls (and any thinking blocks the provider needs echoed back);
- one tool message per tool call, answering it by id;
- user-role notes from the harness: steering notes, budget notices, the working-state card, compaction summaries, and images a tool returned.

Before each request, the manager makes sure every assistant `tool_calls` message is followed directly by the tool messages that answer it. Providers reject anything in between, so a misplaced note is moved after the tool block rather than sent as is (`order_tool_results`).

## How big the window is

`resolve_context_window` (`garuda/context/window.py`) picks the window size:

1. `context.max_tokens` from the agent definition, if set. It is used as is.
2. Otherwise the model's own `max_input_tokens` from litellm's model table, capped at 200,000.
3. Otherwise 128,000.

Not all of it is available for the prompt. The *capacity* is the window minus the output reserve and a safety margin:

| Part | Default | Set with |
| --- | --- | --- |
| Output reserve | 16,000 tokens, or the explicit `model.max_output_tokens`, or the thinking budget plus 4,096 | `context.reserved_output_tokens` |
| Safety margin | 2,000 tokens | `context.safety_margin_tokens` |

For a window Garuda derived itself, the reserve is clamped so at least half the window stays available for the prompt. The output ceiling sent to the provider is never above the reserve, so a full prompt plus a long answer still fits.

## How usage is measured

Re-counting the whole history several times a turn would be slow, so the gauge is an *anchor plus a delta*:

- The **anchor** is the provider's reported prompt size from the last call when there is one. Otherwise it is a single full count over messages and tool schemas, taking the higher of the model's tokenizer and Garuda's own estimate (about four characters per token, with a flat 1,600 tokens per image).
- The **delta** is a cheap estimate of everything appended since.
- An additive **overhead** is learned from the gap between a local count and the provider's figure, and applied when the history is re-counted after a compaction.

Garuda takes the higher reading on purpose: an undercount overflows the window, an overcount only compacts a little early. Each turn's view of the budget is written as a `budget` event with `"stage": "context"`, so you can see what the harness believed before each call.

## Bounded tool output

Every tool result passes through `ToolRunner._shape_or_buffer` (`garuda/core/tool_runner.py`), with one byte budget from `ContextManager.output_budget`:

- The ceiling is `context.max_tool_output_bytes`, 16,384 bytes by default.
- Once the gauge is anchored, the budget is a quarter of the free window (converted at four bytes per token), clamped between a floor and that ceiling.
- The floor is 2,048 bytes, or 6,144 for an error result. An error is the message most likely to change the next action.
- An explicit `read_file` range the model asked for may sit inline at up to twice the ceiling.

If a result is over budget and the run has a session buffer (on by default), the full body is written to the session's `buffers/` directory on the host, even for Docker or remote workspaces. The context gets a stub instead: up to 8 head lines and 24 tail lines (4 and 36 for an error, because tracebacks and test summaries are at the end), capped at 3,000 characters, plus the buffer id. The model can read the rest with `buffer_grep` and `buffer_slice`.

Without a buffer, `shape_observation` (`garuda/context/shaper.py`) keeps the head and tail and drops the middle, with a `[truncated N bytes]` marker. An error keeps 30% head and 70% tail.

## Compaction

`compact_if_needed` runs twice per turn: at the top of the turn, and again just before the model call, after all of that turn's notes have landed. Each time it asks the configured *condenser* whether history must shrink. The default is `microcompact`; `context.condenser` can choose another.

The diagram at the top of the page shows the order.

**Prune first.** When usage reaches 75% of capacity, `MicrocompactCondenser` replaces the contents of old tool results longer than 500 characters with short stubs. "Old" means outside the most recent 12 assistant turns. It also prunes bulky arguments of old tool calls, such as a whole-file `write_file`. Message structure and tool-call ids stay intact. A pruned result that was buffered keeps its `buffer:<id>` pointer. Pruning costs no model call, and all eligible results are pruned at once so the prompt cache is invalidated as rarely as possible.

**Summarise last.** If nothing is left to prune and free tokens are below the summarise threshold, the condenser summarises. The threshold is 7% of capacity by default (at least 2,000 tokens), or `context.summarize_when_free_below_tokens`. The summary is incremental: the model updates running notes from the messages being dropped, and is given the working-state card as established fact, so it only has to add findings, dead ends and reasons. If that model reply is cut off or empty, the condenser keeps any earlier notes and adds a compact transcript of the dropped messages, so the summary is never empty. The history is rebuilt as:

1. the system prompt;
2. the original task, verbatim;
3. `Conversation summary (context compacted):` and the summary;
4. the most recent 12 assistant turns.

To avoid paying for a summary every turn, a second summary waits until the conversation has grown by 8 messages, unless usage is above 92%.

Two other strategies exist: `recent_window` keeps only system, task and recent turns once usage passes 85%, with no model call; `summarizing` always summarises once below the threshold.

**Nothing is lost silently.** Messages a compaction drops are rendered as a plain-text transcript and stored in the buffer as `archive_<n>_<hash>`. The summary message (or a new note after the task) carries the pointer:

```text
[context-archive] 37 earlier messages were compacted out of context. Their full captured transcript is archived in buffer:archive_1_3f9c2a1b — recover details with buffer_grep(buffer_id="archive_1_3f9c2a1b", pattern="...") or buffer_slice(buffer_id="archive_1_3f9c2a1b", start_line=N, end_line=M).
```

Every compaction writes a `summarization` event with the strategy, the action (`prune`, `summarize` or `window`), and the token and message counts before and after.

## The working-state card

After each compaction, `reinject_pinned_state` appends the working-state card (`garuda/context/state_card.py`), unless the same text is already there. The card is assembled from the sources that already own each fact: the `update_goal` and `todo` tools, the acceptance contract, the side-effect ledger's list of written files, and the checks the tool runner saw. Every list in it is bounded (for example 40 files, 20 checks, 5 failures), so the card does not grow with the run.

## When the estimate is wrong

The gauge is an estimate. If the provider still rejects a request as too long, the loop calls `force_compact`. It runs the condenser as if the window were twice over, then drops the middle of the conversation, keeping half the usual recent turns. If the condenser wrote a summary, the summary stays, between the task and those recent turns. Dropped messages are archived as above. The request is retried once; if nothing could be dropped, the original error is reported.

Separately, the first time usage passes 80%, the model gets a note to work economically and to write durable notes to a scratch file before older messages are compacted.

## Context packs

A *context pack* is a small set of generated files that carry the run's state outside the conversation (`garuda/context/pack.py`). `ContextPackManager` is the only writer of two files, `current-task.md` and `handoff.md`, in the session's own directory, never in the workspace. It compiles them deterministically from the working-state card, git evidence and check records, redacts them, and writes each atomically. The pack is re-synced at checkpoints and after every compaction. Because the inputs are the facts, recompiling after a compaction gives the same bytes. The same manager writes `handoff.md` when `garuda runtime handoff --session latest --to codex --confirm` hands a session to another runtime.

Separately, durable project files under `.context/` (`architecture.md`, `decisions.md`, `discoveries.md`, `conventions.md`) become part of the system prompt when `memory.context_pack` is on, and are the first thing trimmed when the prompt is over its cap.

## Forks and briefs

Sometimes a new context should start from an old one. There are three mechanisms, each deliberately narrow.

**Subagent handoff.** `ContextManager.fork` gives a subagent one of three starting points:

| Mode | What the child gets |
| --- | --- |
| `none` | A fresh context |
| `brief` | The system prompt, plus one note with the parent's working-state card and up to 12 buffer ids it can read |
| `full` | A deep copy of the parent's transcript |

The child's condenser keeps the parent's tuning, but for `none` and `brief` it forgets the parent's running notes, which describe work the child never did.

**Session context fork.** `garuda run --fork latest --fork-at 12 -t "Try the other approach"` starts a new session from a saved prefix of a native session's messages (`garuda/core/session_fork.py`). Only messages are copied: files and processes are not restored. Every inherited message is tagged as stale, and the working-state card carries a notice that the filesystem was not restored and inherited evidence must be rechecked.

**Session briefs.** `garuda run --with <name> -t "Continue from that review"` attaches a *brief* of another session, never its transcript (`garuda/context/brief.py`). A brief holds the task, state, changed files, checks (marked stale when the tree has changed since) and the end of the final output. All briefs share one 6,000-character budget, every value is escaped, and the envelope says its content is data, not instructions.

## Why it works this way

- **Prune before summarise.** Pruning is free and keeps the cached prompt prefix; a summary costs model calls and rewrites the history. Summarisation is a late guard on purpose (`garuda/context/window.py`).
- **Disk, not deletion.** Spilling large output and archiving dropped history to the buffer means a smaller window costs at worst a targeted read later, instead of lost information.
- **Facts from the ledger, judgement from the model.** The working-state card is built from records the harness already holds exactly. Asking a model to re-derive them on every summary let it forget an edited file or invent a test result (`garuda/context/state_card.py`).
- **Overestimate on purpose.** Taking the higher of two token counts, and reserving room for the answer, moves the failure mode from "provider rejects the request" to "compact slightly early".

## Next steps

<div class="grid cards" markdown>

-   :material-toolbox: **Next explainer: how tools, skills and MCP servers are loaded**

    ---

    Where an agent's abilities come from, and the order Garuda assembles them in.

    [:octicons-arrow-right-24: Read it](tools-skills-mcp.md)

-   :material-tune: **How-to: context**

    ---

    Set the window size, the output budget and the compaction strategy.

    [:octicons-arrow-right-24: Context](../harness/context.md)

-   :material-notebook: **How-to: memory**

    ---

    Project notes and context packs that survive between runs.

    [:octicons-arrow-right-24: Memory](../harness/memory.md)

-   :material-swap-horizontal: **How agents hand work to each other**

    ---

    The workflow side: artifacts and briefs instead of shared transcripts.

    [:octicons-arrow-right-24: Read it](handoff.md)

</div>

Also: [how the native harness runs a task](native-harness-loop.md), [how sessions are recorded and resumed](sessions.md).
