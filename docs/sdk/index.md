# Python SDK

The `garuda.sdk` package lets your Python program run Garuda: one task or a
multi-turn conversation, on Garuda's native harness or on an external harness
such as Claude Code or Codex. Every SDK run is saved as a Garuda session, like
a CLI run, so `garuda sessions` and the dashboard show it.

## When to use it

Use the SDK when Garuda is one part of a larger Python program: you want the
answer as a Python object, your own tools in the agent, or several turns in
one session. For shell scripts and CI, the CLI is simpler; see
[CI and scripts](../features/ci-and-scripts.md).

## Install

The SDK ships with Garuda; there is nothing else to install. In the virtual
environment where Garuda is installed:

```bash
python -c "import garuda.sdk"
```

Runs on the native harness (the default) need a provider API key, for example
`OPENROUTER_API_KEY` for the default model, or a
[local model alias](../harness/models.md#use-a-local-model) with `api_base`. Runs on an external harness need
that harness installed and logged in, and no API key.

## The public surface

```python
from garuda.sdk import AgentSpec, Conversation, Flows, SoftwareAgent
from garuda.sdk import (
    AgentNotFound,
    FlowConfigInvalid,
    FlowNotFound,
    FlowNotResumable,
    FlowRefused,
    OptionsUnsupportedOnRuntime,
    ToolsUnsupportedOnRuntime,
    UnknownRuntime,
    WorkspaceMissing,
    WorkspaceNotDirectory,
    WorkspaceUnavailable,
)
```

| Name | What it is |
|---|---|
| `SoftwareAgent` | Runs one task per `await agent.run(task)` and returns an `AgentResult` |
| `Conversation` | Several turns in one session; also from `agent.conversation()` |
| `AgentSpec` | A resolved agent definition you can load, inspect and narrow |
| `Flows` | Starts, follows, reads and resumes `garuda.yaml` flows; see [Run workflows from Python](workflows.md) |
| Typed errors | Refusals raised before anything starts; see [Events, streaming and errors](events-and-errors.md) |

`from garuda import AgentSpec, Conversation, SoftwareAgent` works too. The SDK
methods are `async`; call them from `asyncio.run(...)` or your own event loop.

## A first program

```python
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", mode="readonly")
    result = await agent.run("Summarize what this repository does in three sentences")
    print("success:", result.success, "turns:", result.turns)
    print(result.final_message)


asyncio.run(main())
```

Save it as `first.py` and run `python first.py` from a Git checkout. The
session id is in `result.metadata["session_id"]`; `garuda sessions show latest`
shows the same run.

## What the SDK can and cannot do

| You want to | SDK | How, or what to use instead |
|---|---|---|
| Run one task on the native harness | Yes | `await SoftwareAgent(...).run(task)` |
| Pick the model, agent and mode | Yes, native only | `model=`, `agent=`, `mode=` |
| Add your own Python tool | Yes, native only | `agent.register_tool(tool)` |
| Get validated JSON back | Yes, native only | An agent with an output schema; read `result.output` |
| Several turns in one session | Yes | `agent.conversation()` |
| Stream model text as it is generated | Yes, native only | `on_delta=` |
| Answer approval requests in code | Yes, in a conversation | `Conversation(approval_handler=...)` |
| Resume or fork a saved session | Yes, native only | `run(task, resume=...)`, `fork=`, `fork_at=` |
| Run one task on Claude Code, Codex or another harness | Yes | `SoftwareAgent(runtime="claude")` |
| Move a conversation to another harness | Yes, harness to harness | `conversation.switch_runtime("codex")` |
| Turn and time limits | Yes, native only | `AgentSpec.narrow(limits=...)` |
| Token and dollar spend caps | No | `garuda run --max-run-tokens N --max-run-cost-usd X` |
| Run a `garuda.yaml` role (exact model per harness) | No | `garuda run --role NAME` |
| Run, watch or resume a flow | Yes | `await Flows(".").start(name, task)`; see [Run workflows from Python](workflows.md) |
| Acceptance checks (`--check`) and the no-edits guard on a single run | No | `garuda run --check COMMAND`, `garuda run --no-edits`; a flow takes `checks=` |
| Queue background runs | No | `garuda run --bg` |

## Pages in this section

| Page | Covers |
|---|---|
| [Run the harness](harness.md) | `SoftwareAgent` arguments, `run()` parameters and the result |
| [Conversations](conversations.md) | Multi-turn sessions, approvals, `switch_runtime`, `close` |
| [AgentSpec and custom tools](agentspec-and-tools.md) | Load and narrow agent definitions; write a tool |
| [Run an external harness](external-harness.md) | `runtime=` and which options it refuses |
| [Run workflows from Python](workflows.md) | `Flows`: start, follow, read and resume flows; chaining runs yourself |
| [Events, streaming and errors](events-and-errors.md) | Event store, live deltas, typed errors |
| [Examples](examples.md) | Complete programs |

## See also

- How it works: [How the SDK maps onto the runtime](../how-it-works/sdk.md).
- [The Garuda harness](../harness/index.md) and [Multi-agent workflows](../workflows/index.md).
- [Tutorial: call Garuda from Python](../use-cases/automate.md#call-garuda-from-python).
- [CLI reference](../reference/cli.md).
