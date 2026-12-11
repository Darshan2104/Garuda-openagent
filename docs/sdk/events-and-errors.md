# Events, streaming and errors

A native SDK run records **events** (each model call, tool call, result and
check) in an event store, and can stream the model's **live text** to your
code while it is generated. When a run cannot start, the SDK raises a **typed
error** with the same code the CLI prints.

## When to use it

- Show progress while a run works: tool calls as they happen, or the answer as
  it is typed.
- Keep a trace of what the agent did for later analysis.
- Handle refusals (missing workspace, unknown agent, an option a harness cannot
  honour) separately from run failures.

## Quick example

```python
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
model's text while each call streams:

```python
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

```python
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

## See also

- [Run the harness](harness.md), [Conversations](conversations.md).
- [Usage, cost and limits](../features/usage-and-limits.md#failed-call-usage).
- [Troubleshooting](../reference/troubleshooting.md): every error and stop code.
