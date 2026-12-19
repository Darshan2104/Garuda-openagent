# Python SDK

The `garuda.sdk` package lets your Python program run Garuda: one task, a multi-turn conversation or a whole workflow, on Garuda's native harness or on a coding agent you already pay for, such as Claude Code or Codex.

Every SDK run is saved as a Garuda session, like a CLI run, so
`garuda sessions` and the dashboard show it.

## Before you start

The SDK ships with Garuda; there is nothing else to install. Install Garuda
into the Python environment your program runs in (Python 3.12 or newer), then
check that the SDK imports:

```bash
python -m pip install git+https://github.com/Darshan2104/Garuda-openagent
python -c "import garuda.sdk; print('ok')"
```

```text title="What you should see"
ok
```

!!! note "Installed Garuda with `uv tool` or `pipx`?"
    Those put Garuda in its own private environment, so `garuda` works in the
    terminal but `import garuda.sdk` fails in your project. Install it into
    your project's virtual environment as shown above. The
    [quickstart](../overview/quickstart.md) lists the other ways to install.

What a run needs depends on where it runs:

=== "Native harness"

    A provider API key for the model you choose, for example
    `OPENROUTER_API_KEY` for the default model, or a
    [local model alias](../harness/models.md#use-a-local-model) with
    `api_base`. A model with neither is refused before any request.

=== "Claude Code"

    Claude Code installed and logged in. No API key: the harness uses its own
    login. Pass `runtime="claude"`.

=== "Codex"

    Codex installed and logged in. No API key: the harness uses its own
    login. Pass `runtime="codex"`.

## Hello, native harness

Use this to get one answer back as a Python object. It runs Garuda's own agent
loop in the current directory without editing anything.

```python title="hello_harness.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", mode="readonly")
    result = await agent.run("Summarize what this repository does in three sentences")
    print("success:", result.success, "turns:", result.turns)
    print(result.final_message)


asyncio.run(main())
```

Run `python hello_harness.py` from a Git checkout. It prints `success:` and the
number of model turns, then the summary. The session id is in
`result.metadata["session_id"]`; `garuda sessions show latest` shows the same
run. To run the same task on a subscription instead, replace
`mode="readonly"` with `runtime="claude"` or `runtime="codex"`.

## Hello, workflow

Use this to run a multi-step workflow (a flow) and wait for it. It starts the
packaged `plan-build-review` flow: one role plans, one builds, one reviews.

```python title="hello_flow.py"
import asyncio

from garuda.sdk import Flows


async def main():
    flows = Flows(".")
    result = await flows.run("plan-build-review", "Add a /health endpoint that returns ok",
                             on_event=lambda event: print(event.kind, event.step or ""))
    print(result.flow_id, result.state, result.stop.code if result.stop else "")


asyncio.run(main())
```

It prints one line per event (`started`, `step_started plan`,
`step_finished plan` and so on, ending with `finished`), then the flow id, its
state (`completed` or `stopped`) and the stop code if it stopped. The flow's
roles (`planner`, `coder`, `reviewer`) come from your `garuda.yaml`; without
them the call raises `FlowRefused` with code `flow.missing_roles`.
[Your first flow](../workflows/first-flow.md) shows the file.

## I want to…

| I want to… | Use | Page |
|---|---|---|
| Run one task and read the answer | `SoftwareAgent(...).run(task)` | [Run the harness](harness.md) |
| Ask a follow-up in the same session | `agent.conversation()` | [Conversations](conversations.md) |
| Allow or deny the agent's actions in code | `Conversation(approval_handler=...)` | [Conversations](conversations.md#answer-approvals-in-code) |
| Limit turns, time or tools for one call | `AgentSpec.load(...).narrow(...)` | [AgentSpec and custom tools](agentspec-and-tools.md#narrow-it) |
| Get validated JSON back | An agent with an output schema, then `result.output` | [AgentSpec and custom tools](agentspec-and-tools.md#get-structured-json-back) |
| Give the agent my own Python function | `agent.register_tool(tool)` | [AgentSpec and custom tools](agentspec-and-tools.md#write-a-custom-tool) |
| Use my Claude Code or Codex subscription | `SoftwareAgent(runtime="claude")` | [Run an external harness](external-harness.md) |
| Plan, build and review with several agents | `Flows(".").run(name, task)` | [Run workflows from Python](workflows.md) |
| Continue a flow that stopped | `flows.resume(flow_id)` | [Run workflows from Python](workflows.md#resume-a-stopped-flow) |
| Show progress while a run works | `events=`, `on_delta=`, `on_event=` | [Events, streaming and errors](events-and-errors.md) |
| Tell a refusal from a failed run | Typed errors and `result.success` | [Events, streaming and errors](events-and-errors.md#typed-errors) |
| Copy a whole working program | The gallery | [Examples](examples.md) |

## When to use it

Use the SDK when Garuda is one part of a larger Python program: you want the
answer as a Python object, your own tools in the agent, or several turns in
one session. For shell scripts and CI, the CLI is simpler; see
[CI and scripts](../features/ci-and-scripts.md).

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
| `FlowRun`, `FlowResult`, `FlowStep`, `FlowStop`, `FlowEvent`, `FlowSummary` | What `Flows` returns: a running flow, its recorded result and its progress events |
| Typed errors | Refusals raised before anything starts; see [Events, streaming and errors](events-and-errors.md) |

`from garuda import AgentSpec, Conversation, SoftwareAgent` works too. The SDK
methods are `async`; call them from `asyncio.run(...)` or your own event loop.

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

<div class="grid cards" markdown>

-   :material-play-circle-outline: **Run the harness**

    ---

    `SoftwareAgent`: every argument, `run()` and the result it returns.

    [:octicons-arrow-right-24: Run the harness](harness.md)

-   :material-forum-outline: **Conversations**

    ---

    Several turns in one session, approvals in code, switching harness.

    [:octicons-arrow-right-24: Conversations](conversations.md)

-   :material-tune-variant: **AgentSpec and custom tools**

    ---

    Load and narrow an agent definition, get JSON back, write a tool.

    [:octicons-arrow-right-24: AgentSpec and custom tools](agentspec-and-tools.md)

-   :material-connection: **Run an external harness**

    ---

    Claude Code, Codex and others with `runtime=`; which options are refused.

    [:octicons-arrow-right-24: Run an external harness](external-harness.md)

-   :material-sitemap-outline: **Run workflows from Python**

    ---

    `Flows`: start, follow, read and resume flows; chain runs yourself.

    [:octicons-arrow-right-24: Run workflows from Python](workflows.md)

-   :material-pulse: **Events, streaming and errors**

    ---

    The event store, live model text and every typed error.

    [:octicons-arrow-right-24: Events, streaming and errors](events-and-errors.md)

-   :material-code-braces: **Examples**

    ---

    A gallery of complete programs to copy.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

## Next steps

<div class="grid cards" markdown>

-   :material-play-circle-outline: **Run your first task**

    ---

    Start with `SoftwareAgent` and read the result.

    [:octicons-arrow-right-24: Run the harness](harness.md)

-   :material-school-outline: **Follow the tutorial**

    ---

    Call Garuda from Python, step by step.

    [:octicons-arrow-right-24: Call Garuda from Python](../use-cases/automate.md#call-garuda-from-python)

-   :material-cog-transfer-outline: **See what happens underneath**

    ---

    How an SDK call becomes a session, a harness process or a flow.

    [:octicons-arrow-right-24: How the SDK maps onto the runtime](../how-it-works/sdk.md)

</div>

Also: [The native harness](../harness/index.md), [Multi-agent workflows](../workflows/index.md), [CLI reference](../reference/cli.md).
