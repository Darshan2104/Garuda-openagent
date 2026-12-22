# Events, streaming and errors

A native SDK run records events you can watch, streams the model's text as it is generated, and raises a typed error with the CLI's own code when a run cannot start.

- **Events**: each model call, tool call, result and check, in an event store.
- **Live text**: the model's answer while it is being generated.
- **Typed errors**: refusals raised before anything starts.

A flow has its own progress events (`FlowEvent`); see
[Run workflows from Python](workflows.md#following-a-run).

## Before you start

- Garuda installed in the Python environment your program runs in; see the
  [SDK overview](index.md#before-you-start).
- A provider API key or local model: events and live text come from the native
  harness. Typed errors need nothing; they are raised before a model is called.

## When to use it

- Show progress while a run works: tool calls as they happen, or the answer as
  it is typed.
- Keep a trace of what the agent did for later analysis.
- Handle refusals (missing workspace, unknown agent, an option a harness cannot
  honour) separately from run failures.

## Quick example

Use this to show each tool call as the agent makes it.

```python title="watch_tools.py"
import asyncio

from garuda.core.events import EventStore
from garuda.sdk import SoftwareAgent


def show(event):
    if event["type"] == "tool_call":
        print("tool:", event["payload"]["name"], event["payload"]["arguments"])


async def main():
    events = EventStore(on_append=show)
    result = await SoftwareAgent(workspace=".").run("Count the TODO comments in src/", events=events)
    print(result.final_message)
    print(len(events.get_all()), "events")


asyncio.run(main())
```

It prints a `tool:` line for every tool call while the run works, then the
final answer and the number of events recorded.

## Events

An event is a dict:

```json
{"type": "tool_call", "timestamp": "2026-12-07T10:15:02.120Z", "session_id": "…",
 "payload": {"id": "c1", "name": "ls", "arguments": {"path": "."}, "turn": 1}}
```

Common `type` values: `session_start`, `user_message`, `system_prompt`,
`model_response`, `model_call_failed`, `tool_call`, `tool_result`,
`permission_ask`, `verification`, `output_validation`, `budget`,
`turn_metrics`, `summarization`, `session_end`. The `session_end` payload has
`success`, `reason` and `turns`.

Where to get them:

| Source | Gives |
|---|---|
| `SoftwareAgent.run(task, events=EventStore(on_append=callback))` | Every event as it is appended (native runs). The callback must not raise; errors in it are ignored |
| `result.metadata["events"]` | All events of a finished native run |
| `store.get_all()`, `store.get_since(cursor)`, `store.count()` | The store you passed in; `get_since` returns events after an index, for polling |
| `conversation.events` | The native conversation's store, across turns |
| `conversation.trail()` | Normalized events of an external-harness conversation |
| `garuda sessions show SESSION --json` | The saved session record, from any process |

`EventStore` lives in `garuda.core.events`; it is the one non-`garuda.sdk`
import the SDK needs for this. The run also saves events to the session's
directory, so `garuda sessions show` reads them later.

## Live model deltas

Pass `on_delta` to `SoftwareAgent.run` or `Conversation.run` to receive the
model's text while each call streams. Use this to show the answer as it is
typed instead of waiting for the end:

```python title="stream_answer.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    def show(delta):
        if delta.kind == "text":
            print(delta.text, end="", flush=True)
        elif delta.kind == "discard":
            print("\n[stream discarded; the final answer follows]")

    result = await SoftwareAgent(workspace=".").run("Summarize this repository", on_delta=show)
    print("\n" + result.final_message)


asyncio.run(main())
```

It prints the text fragment by fragment as the model writes, then the
assembled final answer.

Each delta is a `LiveDelta` with:

| Field | Meaning |
|---|---|
| `kind` | `text`, `reasoning`, or `discard` (drop what you showed for this call: the stream broke and a non-streamed answer replaced it) |
| `text` | The new fragment |
| `source`, `agent`, `depth` | `None`, `None`, `0` for the run's own calls. With `subagent_deltas=True`, a subagent's session id, agent name and depth |

The callable may be sync or async. Deltas are advisory: tool calls, usage and
the returned result come from the fully assembled response. A callback that
raises is detached for that call (the `model_response` event records
`live_consumer_error`); the run continues. With `subagent_deltas=True`,
group deltas by `source`; workers interleave. Consult and collection children
never stream. `on_delta` on an external harness raises `ValueError`.

## Typed errors

These are raised **before** anything starts, so no session is left half-made.
Each has a `code` attribute matching the CLI's refusal code.

| Error | Code | Base classes | Raised when | What to do |
|---|---|---|---|---|
| `WorkspaceMissing` | `workspace.missing` | `WorkspaceUnavailable`, `FileNotFoundError` | `workspace=` does not exist | Create it or fix the path |
| `WorkspaceNotDirectory` | `workspace.not_directory` | `WorkspaceUnavailable`, `NotADirectoryError` | `workspace=` is a file | Pass the directory |
| `WorkspaceUnavailable` | either of the above | `OSError` | Catch both at once | |
| `AgentNotFound` | `agent.not_found` | `FileNotFoundError` | `agent=` names no definition (also `AgentSpec.load`, `from_file`) | `garuda agent list` shows names |
| `UnknownRuntime` | `harness.unknown` | `ValueError` | `runtime=` (or `switch_runtime(target)`) names no configured runtime | Pick one of `error.known` |
| `OptionsUnsupportedOnRuntime` | `sdk.options_unsupported` | `ValueError` | A native-only option on an external harness | See [the table](external-harness.md#options-refused-on-a-harness) |
| `ToolsUnsupportedOnRuntime` | `sdk.tools_unsupported` | `ValueError` | Custom or project tools on an external harness | Use `runtime="native"` |
| `FlowRefused` | the CLI's (`flow.unknown`, `flow.missing_roles`, `task.missing`, …) | `RuntimeError` | `Flows.start`, `run` or `resume` is refused before a step runs | Read `code`; see [Run workflows from Python](workflows.md#errors) |
| `FlowConfigInvalid` | `config.invalid`, `config.not_project_file`, … | `FlowRefused` | The layered `garuda.yaml` is invalid | Fix the file; `garuda config check` names the value |
| `FlowNotFound` | `flow.session_not_found`, `flow.not_a_flow` | `FlowRefused` | `Flows.get`, `trajectory` or `resume` names no flow in the project | `Flows.list_flows()` shows ids |
| `FlowNotResumable` | `flow.already_completed`, `flow.stop_not_resumable`, `flow.quarantined`, `flow.interrupted_unsettled` | `FlowRefused` | `Flows.resume` of a completed flow, an unresumable stop, or a flow whose launched step never settled (cancelled or killed mid-step) | Start a new flow. Other `resume` refusals (`flow.resume_quota_wait`, `flow.recovery_required`, `flow.operation_managed`) stay plain `FlowRefused`: act or wait, then resume again |

Use this wrapper when the options come from a user or a configuration file,
so a typo ends with a clear message instead of a traceback:

```python title="run_safely.py"
import asyncio

from garuda.sdk import (
    AgentNotFound,
    OptionsUnsupportedOnRuntime,
    SoftwareAgent,
    ToolsUnsupportedOnRuntime,
    UnknownRuntime,
    WorkspaceUnavailable,
)


async def run_safely(task: str, **options):
    try:
        return await SoftwareAgent(**options).run(task)
    except WorkspaceUnavailable as error:
        raise SystemExit(f"{error.code}: {error}")
    except AgentNotFound as error:
        raise SystemExit(f"{error.code}: {error}")
    except UnknownRuntime as error:
        raise SystemExit(f"{error.code}: choose one of {', '.join(error.known)}")
    except (OptionsUnsupportedOnRuntime, ToolsUnsupportedOnRuntime) as error:
        raise SystemExit(f"{error.code}: {error}")


asyncio.run(run_safely("Summarize this repository", workspace=".", runtime="claude"))
```

It returns the `AgentResult`, or exits with the error's code and message.

A refusal needs no model and no login, so you can try one now:

```python title="refusal.py"
import asyncio

from garuda.sdk import SoftwareAgent, WorkspaceUnavailable


async def main():
    try:
        await SoftwareAgent(workspace="./does-not-exist").run("Summarize this repository")
    except WorkspaceUnavailable as error:
        print(error.code, "|", error)


asyncio.run(main())
```

```text title="What you should see"
workspace.missing | ./does-not-exist does not exist
```

Other exceptions you may meet, not exported from `garuda.sdk`:

| Exception | From | When |
|---|---|---|
| `AgentSpecError` (code `agent.narrow_refused`, `agent.invalid_value`, …) | `garuda.agents.spec` | `AgentSpec.narrow` widened something, or a definition is invalid |
| `RegistryError` | `garuda.runtime` | The runtime is disabled in your settings |
| `LeaseConflictError` | `garuda.workspace.lease` | Another session is editing the same workspace |
| `RuntimeClosedError` | `garuda.runtime` | `run()` on a harness conversation after a cancelled turn closed it |
| `ValueError` | | `subagent_deltas` without `on_delta`; `on_delta` or `fork` on a harness; `register_tool` with a duplicate name |
| `RuntimeError` | | A second concurrent `run()` on one conversation, or `run()` while it is closing |

## A failed run is not an exception

!!! note "Two kinds of failure"
    A **refusal** (the run never started) raises one of the errors above. A
    **failed run** (it started, then stopped) returns a result with
    `success=False`.

A run that starts and then fails (turn budget, deadline, model error, a
completion gate that never passed) **returns** an `AgentResult` with
`success=False`. Read `result.metadata.get("error_code")` and
`result.final_message` for the reason, and the `session_end` event's `reason`.
A model provider error during the run is also reported this way, not raised.

## Limits and gotchas

- `events=` is refused on an external harness (`OptionsUnsupportedOnRuntime`);
  use a conversation and `trail()` there.
- The event store holds every event in memory for the run. For long runs, read
  incrementally with `get_since(cursor)` and keep only what you need.

## Next steps

<div class="grid cards" markdown>

-   :material-sitemap-outline: **Flow events and errors**

    ---

    `FlowEvent`, `FlowResult` and the `FlowRefused` family.

    [:octicons-arrow-right-24: Run workflows from Python](workflows.md#following-a-run)

-   :material-lifebuoy: **Troubleshooting**

    ---

    Every error and stop code, with what to do.

    [:octicons-arrow-right-24: Troubleshooting](../reference/troubleshooting.md)

-   :material-counter: **Usage, cost and limits**

    ---

    What a failed model call still costs, and where it is recorded.

    [:octicons-arrow-right-24: Usage and limits](../features/usage-and-limits.md#failed-call-usage)

-   :material-code-braces: **Examples**

    ---

    Complete programs to copy.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

Also: [Run the harness](harness.md), [Conversations](conversations.md), [How sessions are recorded and resumed](../how-it-works/sessions.md).
