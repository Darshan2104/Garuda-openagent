# How the native harness runs a task

How `garuda run` and `garuda chat` drive a model one turn at a time, until the work is accepted, the budget runs out, or something stops the run.

```mermaid
flowchart TD
  setup["Build the prompt, pick the tools"] --> top["Top of turn: compact if needed, add queued notes"]
  top --> budget{"Budget left?"}
  budget -- "yes" --> model["One model call"]
  budget -- "no: the reserved final turn is used" --> final["Forced final submission: only task_complete is offered"]
  model --> tools{"Did the model ask for tools?"}
  tools -- "no" --> nudge["Nudge to keep working, or end when no gate is on"]
  tools -- "yes" --> run["Screen and run each call"]
  run --> done{"task_complete accepted by the gate?"}
  done -- "yes" --> ok["Run ends: success"]
  done -- "no" --> top
  nudge --> top
  click setup "../../harness/agent-definitions/" "Agent definitions"
  click top "../context/" "How the harness manages context"
  click budget "../../harness/budgets-and-checks/#turn-and-time-limits" "Turn and time limits"
  click run "../permissions/" "How a tool call gets screened"
  click done "../../harness/budgets-and-checks/#the-agents-own-self-check" "The agent's own self-check"
```

## In one paragraph

Garuda builds one system prompt and one tool list, then repeats a simple cycle. Each cycle, called a turn, is one model call followed by the tool calls the model asked for. Every tool call is screened by the permission rules before it runs, and its result goes back to the model on the next turn. The run ends when the model calls `task_complete` and the completion gate accepts the evidence. If the turn or time budget runs out first, the model gets one reserved final turn and then one forced submission, so finished work is still reported.

**In brief**

- Before the first model call, Garuda builds a system prompt from labelled sections, picks the tools, and seeds the conversation with that prompt and your task.
- Each *turn* is one model call plus the tool calls it asked for. Between turns the harness checks the budget, compacts the context if needed, and may add short steering notes.
- A run normally ends when the model calls `task_complete` and the completion gate accepts it. A plain text answer does not end it while that gate is on.
- Turn, wall-clock and spend budgets each have a defined wind-down: a reserved final turn, then one forced submission with `task_complete` as the only tool.

The loop itself is `DefaultAgent.run` in `garuda/core/loop.py`. It only drives turns. Setup lives in `garuda/core/run_state.py`, the notes it injects in `garuda/core/steering.py`, tool execution in `garuda/core/tool_runner.py`, and the end-of-run decision in `garuda/core/termination.py` and `garuda/core/completion.py`.

## 1. Assembling the prompt

A native run needs a model it can reach. A model with no provider API key and no local `api_base` is refused before any request is sent, with `model.credential_missing` (`garuda/model/credentials.py`); see [Models](../harness/models.md).

The system prompt is planned before any request is sent (`garuda/agents/prompt.py`). It is a list of labelled sections in a fixed order, stable parts first, so a provider's prompt cache can reuse the prefix:

1. The agent's instructions (the packaged base, any `extends` chain, then this agent).
2. User memory: `AGENTS.md` in your Garuda home, when `memory.user` is on.
3. The skills index (names and descriptions; see [tools, skills and MCP](tools-skills-mcp.md)).
4. Project memory files, labelled with their path.
5. Accepted project notes from `.agent/memory.md`.
6. The durable context pack under `.context/`, when `memory.context_pack` is on.

Each memory file is cut at `memory.max_chars`, and the whole prompt at `memory.max_total_chars`. The prompt must also fit the model's token budget after the output reserve. Over a cap, the context pack shrinks first, then notes, then project memory. Instructions and skills are never cut. A version 1 agent definition whose instructions do not fit is refused instead.

You can print this static prompt without running anything:

```bash
garuda agent prompt build
```

At run time `prepare_run` (`garuda/core/run_state.py`) adds what only the run knows. Unless `--no-bootstrap` is set, it probes the workspace and appends an environment snapshot to the system prompt. It then seeds the context with two messages: the system prompt and your task. The loop records a SHA-256 digest of the system message it actually sends (a `system_prompt` event), never the text.

## 2. Choosing the tools

`prepare_run` also fixes the tool list for the whole run:

- It filters to the agent's allowed tools.
- It adds tools the configuration asks for, such as `remember` when `memory.notes: propose` is set, or `consult` when consult targets exist.
- It drops built-in tools that can only fail in this posture. The `contract` tool is left out when the acceptance contract is off, and the `buffer_*` readers are left out when there is no output buffer. Every schema is sent on every call, so an unusable tool costs tokens and invites a wasted turn.
- It builds the terminal strategy. By default that is `TaskCompletionStrategy`, which wraps the completion gate around `task_complete`.

The tool schemas are handed to the context manager, because they count against the window too (see [how the harness manages context](context.md)).

## 3. The turn loop

The diagram at the top of the page shows one pass. Each pass of the `for` loop in `DefaultAgent.run` is one turn, up to `max_turns` (200 by default):

1. **Compaction check.** `compact_if_needed` asks the context manager whether the history still fits. If it compacts, the goal, todo list and acceptance criteria are pinned back in.
2. **Steering flush.** Notes queued during the previous turn are appended now, at a point where no tool call is open. The run's state is checkpointed.
3. **Budget checks.** `Steering.open_turn` adds budget notices and decides whether the run must stop (section 6).
4. **Preflight.** With `context.request_preflight` on (the default), compaction is checked once more. Everything appended since step 1 is now in the prompt, so this is the first moment the real request size is known.
5. **Model call.** One call, streamed when a live output consumer is attached. If the provider rejects the prompt as too long, the context is force-compacted and the call is retried once.
6. **Record.** The response becomes a `model_response` event and an assistant message. If the model was cut off at its output limit, a note saying so is queued for the next turn.

## 4. Running tool calls

When the response carries tool calls, the loop splits them into contiguous segments. Adjacent read-only calls (`read_file`, `grep`, `glob`, `ls`, `web_fetch` and others listed in `PARALLEL_SAFE_TOOLS`) run concurrently, at most `max_parallel_reads` (8) at a time. Everything else runs one by one, in the order the model asked for. Only adjacent reads are grouped, so a read that came before a write still runs before it.

Each sequential call goes through `ToolRunner`:

1. **Screen.** The permission engine decides allow, ask or deny ([how a tool call gets screened](permissions.md)). Then before-tool hooks run. A hook may block the call, or rewrite it; a rewritten call needs its own permission decision.
2. **Repeat guard.** A call that has already failed the same way 4 times is refused before it runs (`garuda/core/repeat_guard.py`); the third identical failure first gets a note that names the call. The guard only refuses a call whose outcome cannot change. A wait, a network call or a process probe is never refused. While a background task is running, or for 5 minutes after a detached launch, nothing is refused; when that work ends, every recorded failure is re-armed, so the same read runs again and may now succeed. A successful call that may have changed the workspace re-arms failures the same way.
3. **Execute.** The tool runs against the workspace `Environment`. Ordinary exceptions become error results.
4. **After-tool hooks**, then the result is shaped to the output budget (or spilled to the session buffer) and appended as a tool message.

A denied or blocked call still gets a tool result explaining why, so the transcript stays valid: every assistant `tool_calls` block is answered.

After the calls, the loop updates its stuck detectors. Three consecutive failing tool steps trigger a note asking for a different approach. The same call (or the same batch of calls) three times in a row triggers a repetition note. Both escalate if ignored.

## 5. How a run finishes

A run ends successfully in one of three ways.

**Through `task_complete`.** When the sequential walk reaches a call to the terminal tool, the loop hands it to the terminal strategy instead of the tool runner. The default completion gate (`garuda/core/completion.py`) checks, depending on the mode:

- that the call carries a summary of at least ten characters;
- that a file the summary says was written ("Wrote out.md.") exists, or was written in this session by a write tool or a `bash` command naming it; this runs before any verification commands;
- the acceptance contract, when it is on (`--mode eval`);
- a sweep of background processes the run started, when that is on;
- the `verification_commands` the call lists, which are run again against the workspace, under the same permission engine;
- an LLM judge verdict, only when `enable_llm_verifier` is on.

If the gate accepts, every open tool call in that response is closed and a `session_end` event is written with `"success": true`. If it rejects, the feedback becomes the tool result and the loop continues. Repeated rejections add a note asking the model to address the feedback rather than resubmit.

**Through a tool that ends the turn.** A tool that has validated the run's outcome itself can return `ToolResult(ends_turn=True)`. The run then ends as completed: later calls in the same response are answered as not run, the completion gate is skipped, and the model is not called again. The flag is off by default and ignored on an error result. The only built-in tools that use it are the ones a native [`orchestrate`](../workflows/orchestrate.md) lead gives its decision with.

**Through a plain answer, only without a gate.** If the model answers without any tool call and the structural gate (`enable_verifier`) is off and no output schema is set, that answer ends the run. With the gate on, which is the default in every mode, a tool-free answer instead gets a nudge to keep working or call `task_complete`. After 3 such answers in a row the note becomes specific; after `no_tool_stop_after` (5) the run winds down with reason `no_tool_calls`. In an interactive chat (the dashboard's **Chat** and `garuda chat`) a tool-free answer with text is instead the turn's reply: the turn ends there, recorded as a normal successful turn, with no nudge, and waits for your next message (an empty response still gets the nudge). Unattended runs (`garuda run`, flows, starters, evals) are unchanged.

## 6. Budgets and the wind-down

Three budgets bound a run:

| Budget | Set with | What happens at the limit |
| --- | --- | --- |
| Turns | `--max-turns`, `limits.max_turns` | Final turn reserved, then forced submission |
| Wall clock | `--deadline-sec`, `limits.deadline_sec` | Same wind-down, measured as a fraction of the time |
| Spend | `--max-run-tokens`, `--max-run-cost-usd` | The next model call is refused; the run ends with reason `spend_limit` |

For turns and wall clock, `Steering.open_turn` measures the spent fraction as whichever of the two is further along. At 50% and 80% it asks the model to state what it has established, what it has ruled out, and whether its approach still pays. It also posts a notice when a quarter of the turns remain and when 5 remain.

When the fraction reaches 1.0, or the last turn arrives, the harness marks that turn as the reserved final turn and tells the model to commit its best answer now. If the turn after that comes and nothing has been accepted, the loop leaves the `for` loop and runs `_final_submission`:

- it sends one more request whose tool list contains only the terminal tool;
- the model's call is judged by the same gate, on its own evidence;
- if the gate accepts, the run succeeds with `"via": "final_submission"` on its `session_end` event.

Otherwise the run fails and reports the last substantive text the model wrote, so work that was done is not thrown away:

```json
{"type": "session_end", "payload": {"success": false, "reason": "max_turns", "turns": 200, "final_answer_offered": true}}
```

The spend gate (`garuda/core/spend.py`) is different. It is created once at the root of a run and shared by reference with subagents and auxiliary calls (summarizer, verifier). Each call reserves its estimated tokens before it is sent, under a lock, and is settled with the provider's reported usage afterwards. A dollar cap is a stop, not a prepaid amount: a call already in flight can overshoot it.

## 7. Other ways a run ends

- **Model error.** If the model call fails after the client's own retries, the run ends with reason `model_error`.
- **Workspace lost.** If the environment becomes unavailable mid-turn, every unanswered call in that response is closed and the run aborts.
- **Repeated failure.** When the repeat guard has refused a call often enough (`repeat_failure_stop_after`, 5), the run takes the same wind-down path as an exhausted budget, with reason `repeated_failure`.

## Why it works this way

- **One turn, one decision point.** Keeping steering notes queued until the top of the next turn means they never land between an assistant's tool calls and their results. Providers reject that shape outright, which would cost the whole run.
- **A message cannot force a commit; a tool list can.** The forced final submission exists because models often read "this is your final turn" and keep investigating. Offering only `task_complete` makes "submit or say nothing" the whole choice, while the gate still judges real evidence (see the docstring of `_final_submission`).
- **Cheap by default.** The `interactive` mode turns on only checks that cost no model call. The stricter gates are opt-in through `--mode eval` or `--mode rigorous` (`garuda/core/modes.py`).
- **Separate collaborators.** The loop was split into run state, steering, tool runner and completion so that a fix to one area does not carry the risk of all of them (module docstring of `garuda/core/loop.py`).

## Next steps

<div class="grid cards" markdown>

-   :material-shield-check: **Next explainer: how a tool call gets screened**

    ---

    Allow, ask or deny: what happens between the model's request and the tool running.

    [:octicons-arrow-right-24: Read it](permissions.md)

-   :material-console: **How-to: run and chat**

    ---

    Use the loop: `garuda run` for one task, `garuda chat` for a conversation.

    [:octicons-arrow-right-24: Run and chat](../harness/run-and-chat.md)

-   :material-timer-sand: **How-to: budgets and checks**

    ---

    Set turn, time and spend limits, and the checks a run must pass.

    [:octicons-arrow-right-24: Budgets and checks](../harness/budgets-and-checks.md)

-   :material-book-open-variant: **Reference: `garuda run`**

    ---

    Every flag of the command this page describes.

    [:octicons-arrow-right-24: CLI reference](../reference/cli.md#garuda-run)

</div>

Also: [the native harness](../harness/index.md), [how the harness manages context](context.md), [how tools, skills and MCP servers are loaded](tools-skills-mcp.md), [how sessions are recorded and resumed](sessions.md).
