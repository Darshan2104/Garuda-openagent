# Run an external harness from Python

Pass `runtime=` to run a task on Claude Code, Codex or another external
harness instead of Garuda's native loop. Garuda launches the harness over the
Agent Client Protocol (ACP), sends your task as one turn, records the session
and returns an `AgentResult`. No provider API key is needed: the harness uses
its own login.

## When to use it

- You have a Claude Code or Codex subscription and no provider API key.
- Your program wants a harness's answer as a Python object, saved as a Garuda
  session.

## Quick example

```python
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", runtime="claude")
    result = await agent.run("List the Python files here and say what each does. Do not edit anything.")
    print("ended turn:", result.success)
    print("session:", result.metadata["session_id"])
    print(result.final_message)


asyncio.run(main())
```

`garuda runtime list` shows the runtime ids you can use. The shipped catalog
has `claude`, `codex`, `cursor`, `opencode`, `pi`, `goose` and `omp`; trusted
settings can add more.

## What happens

1. The runtime id is resolved in the trusted catalog. An unknown id raises
   `UnknownRuntime` (code `harness.unknown`; its `known` attribute lists the
   configured ids). A disabled one is refused too.
2. Garuda starts the harness in a mode that sends approval requests to Garuda,
   records the session (`model: acp:<runtime>`, `agent: <runtime>`) and the
   workspace's starting state.
3. Your task is sent as one prompt. The harness works with its own model and
   tools until it ends its turn.
4. Garuda closes the harness, records its usage report and returns.

`result.success` is `True` when the harness **ended its turn**, whatever it
answered. Garuda did not verify the work. `result.final_message` is the
harness's message text; `result.messages` is empty; `metadata` holds
`runtime`, `api` and `session_id`.

## Approvals

`SoftwareAgent.run` answers no approvals: every permission request the harness
sends (a shell command, an edit it must ask for) is **denied** and recorded, as
in a headless `garuda run --runtime claude`. To answer them, use a
conversation with a handler:

```python
from garuda.sdk import Conversation


async def ask_me(action: str) -> bool:
    return input(f"allow {action}? [y/N] ").strip().lower() == "y"


async def main():
    conversation = Conversation(workspace=".", runtime="codex", approval_handler=ask_me)
    try:
        result = await conversation.run("Fix the failing test in tests/test_retry.py")
        print(result.final_message)
    finally:
        await conversation.close()
```

(`input()` blocks the event loop; it is fine in a small script, not in a
server.)

## Options refused on a harness

A harness runs its own model, agent, tools and MCP servers on this host, so
options that would be silently ignored are refused **before the harness
starts**:

| Option | Raises | Instead |
|---|---|---|
| `model=`, `reasoning_model=`, `collection_model=`, `model_binding=` | `OptionsUnsupportedOnRuntime` (`sdk.options_unsupported`) | Configure the harness, or use a `garuda.yaml` role: `garuda run --role NAME` |
| `agent=` other than `"build"` | `OptionsUnsupportedOnRuntime` | `garuda run --role NAME --agent NAME` projects an agent onto a role |
| `mcp_config=` | `OptionsUnsupportedOnRuntime` | Configure MCP servers in the harness |
| `mode=` other than `standard` or `interactive` | `OptionsUnsupportedOnRuntime` | `garuda run --runtime ID --mode readonly` runs a confined read-only harness |
| `workspace_kind=` other than `"local"`, `docker_image=`, `docker_host=` | `OptionsUnsupportedOnRuntime` | The CLI's `--mode readonly` confines a harness in Docker |
| `run(resume=...)`, `resume_all_projects=True`, `events=` | `OptionsUnsupportedOnRuntime` | `agent.conversation()` for several turns; `garuda run --runtime ID --resume SESSION -t "…"` to continue a saved session |
| `register_tool(...)`, `extra_tools=`, `load_project_tools=True` | `ToolsUnsupportedOnRuntime` (`sdk.tools_unsupported`) | `runtime="native"` |
| `run(on_delta=...)`, `run(fork=...)` | `ValueError` | `runtime="native"` |

All of these are `ValueError` subclasses. The exact model a harness uses is
its own default unless you run a role from the CLI.

## Several turns and switching harness

`agent.conversation()` (or `Conversation(runtime=...)`) keeps **one harness
session** open across turns. `conversation.switch_runtime("codex")` moves it
to another harness with a handoff. See [Conversations](conversations.md).

## Limits and gotchas

- The harness runs as its own process on your machine with its own
  permissions. Garuda's modes, sandboxes and completion gates do not apply
  inside it.
- If the harness fails to start, Garuda closes it and records the session as
  failed, then re-raises the error.
- A usage limit reached during the turn raises the harness's error
  (`harness.limit_reached`); the SDK does not wait for the reset.
- To run a sequence of harness steps with review and recovery, use a flow; see
  [Run workflows from Python](workflows.md).

## See also

- [Connecting harnesses over ACP](../guides/external-harnesses.md).
- [Routing and handoff](../features/routing-and-handoff.md).
- [Events, streaming and errors](events-and-errors.md).
- [Example program: `examples/python-sdk/run_agent.py`](examples.md#run-claude-code-or-codex).
