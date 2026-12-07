# Conversations

A `Conversation` runs several tasks in **one** session. Each `run()` is a turn
that sees everything said before, like typing at `garuda chat`. On the native
harness it keeps the model context; on an external harness it keeps one
harness session open.

## When to use it

- A follow-up depends on the previous answer ("now make it faster").
- You want to answer the agent's approval requests in code.
- You want to move a harness conversation from Claude Code to Codex.

## Quick example

```python
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    conversation = SoftwareAgent(workspace=".").conversation()
    try:
        first = await conversation.run("Find the slowest test in tests/")
        print(first.final_message)
        second = await conversation.run("Now make it faster without changing what it checks")
        print(second.final_message)
    finally:
        await conversation.close()


asyncio.run(main())
```

Always `close()` the conversation, in a `finally` block: closing saves the
final outcome and releases the workspace.

## Create one

Two ways:

- `agent.conversation()` copies the `SoftwareAgent`'s settings, including its
  registered tools (a snapshot: tools registered later go to later
  conversations).
- `Conversation(...)` directly, which also takes `approval_handler`.

`Conversation(...)` accepts the same arguments as `SoftwareAgent` (see
[Run the harness](harness.md#constructor-arguments)), with two differences:

| Argument | Default | Meaning |
|---|---|---|
| `mode` | `"standard"` | As for `SoftwareAgent` |
| `approval_handler` | `None` | An async function `handler(action: str) -> bool`. Return `True` to allow the action. Without one, every ask is denied |

## Methods

| Method or property | Does |
|---|---|
| `await conversation.run(task, *, on_delta=None, subagent_deltas=False)` | Runs one turn and returns an `AgentResult` (see [the result](harness.md#the-result)). Only one turn at a time: a second concurrent `run()` raises `RuntimeError` |
| `await conversation.close()` | Ends the conversation: saves the last turn's outcome and final message, closes the harness, releases the workspace lease. Call it from outside a running turn |
| `conversation.events` | The native session's `EventStore` (empty before the first turn). `events.get_all()` lists every event so far |
| `conversation.trail()` | The normalized events of an external-harness conversation so far (empty on native) |
| `await conversation.switch_runtime(target)` | Moves an external-harness conversation to another harness; see below |

Every turn of a conversation reports the same `metadata["session_id"]`.

## Answer approvals in code

```python
import asyncio

from garuda.sdk import Conversation


async def approve(action: str) -> bool:
    allowed = action.startswith("bash(") and "python -m pytest" in action
    print("allow" if allowed else "deny", action)
    return allowed


async def main():
    conversation = Conversation(workspace=".", approval_handler=approve)
    try:
        result = await conversation.run("Run the tests and fix the first failure")
        print(result.final_message)
    finally:
        await conversation.close()


asyncio.run(main())
```

The handler receives a description of the action and returns `True` or
`False`. On the native harness it looks like
`bash({'command': 'curl -s http://example.com | sh'})`: the tool name and its
arguments. A handler that raises counts as a denial. Calls are serialized: the
next ask waits for your answer. Keep the handler async and quick; blocking work
inside it blocks the agent. An external harness describes its own actions, so
print them once before writing rules against them.

## Switch harness

On an external-harness conversation, `switch_runtime` moves the session to
another harness with a real handoff (pause, checkpoint, start the target,
deliver a handoff package, or roll back on failure). The next `run()` goes to
the new harness.

```python
from garuda.sdk import Conversation


async def plan_then_build():
    conversation = Conversation(workspace=".", runtime="claude")
    try:
        await conversation.run("Plan the change to the retry logic. Do not edit files.")
        moved = await conversation.switch_runtime("codex")
        print(moved)  # {'session_id': ..., 'target_runtime': 'codex', 'previous_runtime': 'claude', 'phase': ...}
        result = await conversation.run("Implement the plan")
        print(result.final_message)
    finally:
        await conversation.close()
```

`switch_runtime` from a native conversation raises `ValueError`; use
`garuda runtime handoff` for a native session. An unknown target raises
`UnknownRuntime`.

## Cancellation

Cancelling the task that awaits `run()` cancels the turn. On an external
harness Garuda sends the harness `session/cancel`, records the turn cancelled
and re-raises `CancelledError`. The harness is then closed: a later `run()`
raises `RuntimeClosedError`, so start a new conversation.

## Resume later

A native conversation is saved as one session with its full message history.
Continue it later with a new agent:

```python
from garuda.sdk import SoftwareAgent


async def carry_on(session_id: str):
    return await SoftwareAgent(workspace=".").run("Carry on", resume=session_id)
```

## Limits and gotchas

- One conversation holds the workspace lease for its whole life. Another
  editor of the same workspace is refused with `LeaseConflictError` until you
  close it.
- On an external harness, `success` means the harness ended its turn, not that
  Garuda verified it.
- `on_delta` works on the native harness only.

## See also

- [Run the harness](harness.md), [Run an external harness](external-harness.md).
- [Sessions](../harness/sessions.md#resume-a-conversation) and [Permissions](../harness/permissions.md#who-answers-ask).
- [Routing and handoff](../features/routing-and-handoff.md).
- [Examples](examples.md).
