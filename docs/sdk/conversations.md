# Conversations

A `Conversation` runs several tasks in one session: each `run()` is a turn that sees everything said before, like typing at `garuda chat`.

On the native harness it keeps the model context; on an external harness it
keeps one harness session open.

## Before you start

- Garuda installed in the Python environment your program runs in; see the
  [SDK overview](index.md#before-you-start).
- A provider API key or local model for the native harness, or Claude Code or
  Codex installed and logged in for `runtime="claude"` or `runtime="codex"`.

## Quick example

Use a conversation when a follow-up depends on the previous answer.

```python title="two_turns.py"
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

It prints the answer to each turn. The second turn knows which test the first
one found.

!!! warning "Always close the conversation"
    Call `close()` in a `finally` block. Closing saves the final outcome and
    releases the workspace; until then no other session can edit it.

## When to use it

- A follow-up depends on the previous answer ("now make it faster").
- You want to answer the agent's approval requests in code.
- You want to move a harness conversation from Claude Code to Codex.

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

=== "Native harness"

    ```python
    from garuda.sdk import Conversation

    conversation = Conversation(workspace=".", model="openrouter/openai/gpt-4o-mini")
    ```

=== "Claude Code"

    ```python
    from garuda.sdk import Conversation

    conversation = Conversation(workspace=".", runtime="claude")
    ```

=== "Codex"

    ```python
    from garuda.sdk import Conversation

    conversation = Conversation(workspace=".", runtime="codex")
    ```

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

Use this when the agent should be allowed some actions and not others, for
example running the tests but nothing else in the shell.

```python title="approve_tests_only.py"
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

It prints `allow` or `deny` with each action the agent asked for, then the
agent's final message.

The handler receives a description of the action and returns `True` or
`False`. On the native harness it looks like
`bash({'command': 'curl -s http://example.com | sh'})`: the tool name and its
arguments. A handler that raises counts as a denial. Calls are serialized: the
next ask waits for your answer. Keep the handler async and quick; blocking work
inside it blocks the agent. An external harness describes its own actions, so
print them once before writing rules against them.

## Switch harness

Use this when one harness should plan and another should build in the same
conversation. On an external-harness conversation, `switch_runtime` moves the
session to another harness with a real handoff (pause, checkpoint, start the
target, deliver a handoff package, or roll back on failure). The next `run()`
goes to the new harness.

```python title="plan_then_build.py"
import asyncio

from garuda.sdk import Conversation


async def main():
    conversation = Conversation(workspace=".", runtime="claude")
    try:
        await conversation.run("Plan the change to the retry logic. Do not edit files.")
        moved = await conversation.switch_runtime("codex")
        print(moved["previous_runtime"], "->", moved["target_runtime"], moved["phase"])
        result = await conversation.run("Implement the plan")
        print(result.final_message)
    finally:
        await conversation.close()


asyncio.run(main())
```

`switch_runtime` returns a dict with `session_id`, `target_runtime`,
`previous_runtime` and `phase`; the script prints `claude -> codex` with the
handoff's final phase, then Codex's final message.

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
Use this to continue it later, from another process, with a new agent:

```python title="carry_on.py"
import asyncio
import sys

from garuda.sdk import SoftwareAgent


async def main(session_id: str):
    result = await SoftwareAgent(workspace=".").run("Carry on", resume=session_id)
    print(result.final_message)


asyncio.run(main(sys.argv[1]))
```

Run it as `python carry_on.py SESSION_ID`; `garuda sessions` lists the ids. It
prints the agent's next answer.

## Limits and gotchas

- One conversation holds the workspace lease for its whole life. Another
  editor of the same workspace is refused with `LeaseConflictError` until you
  close it.
- On an external harness, `success` means the harness ended its turn, not that
  Garuda verified it.
- `on_delta` works on the native harness only.

## Next steps

<div class="grid cards" markdown>

-   :material-connection: **Run an external harness**

    ---

    Conversations on Claude Code or Codex, and what they refuse.

    [:octicons-arrow-right-24: Run an external harness](external-harness.md)

-   :material-pulse: **Events, streaming and errors**

    ---

    Read a conversation's events and stream its text.

    [:octicons-arrow-right-24: Events, streaming and errors](events-and-errors.md)

-   :material-swap-horizontal: **Routing and handoff**

    ---

    How a session moves between harnesses, from the CLI.

    [:octicons-arrow-right-24: Routing and handoff](../features/routing-and-handoff.md)

-   :material-code-braces: **Examples**

    ---

    A two-turn conversation with an approval handler.

    [:octicons-arrow-right-24: Examples](examples.md#multi-turn-conversation)

</div>

Also: [Run the harness](harness.md), [Sessions](../harness/sessions.md#resume-a-conversation), [Permissions](../harness/permissions.md#who-answers-ask).
