# How the SDK maps onto the runtime

The Python SDK in `garuda.sdk` is a thin layer over the same code paths the CLI uses: `SoftwareAgent.run` is one `garuda run`, `Conversation` holds one session open across turns, and `Flows` is `garuda flow run`, `show` and `resume`.

```mermaid
flowchart TD
    agent["SoftwareAgent.run<br/>one task"] -->|"runtime= argument"| pick{"Which harness?"}
    conv["Conversation.run<br/>many turns, one session"] -->|"runtime= argument"| pick
    flows["Flows.start / run / resume"] -->|same service as the CLI| service["FlowExecutionService"]
    service -->|each step, by its role| pick
    pick -->|native| native["Garuda's own agent loop"]
    pick -->|claude, codex, ...| acp["ACP adapter<br/>drives the external harness"]
    native -->|saved as| record["Session record<br/>garuda sessions, dashboard"]
    acp -->|saved as| record
    click agent "../../sdk/harness/" "Run the harness from Python"
    click conv "../../sdk/conversations/" "Conversations"
    click flows "../../sdk/workflows/" "Run workflows from Python"
    click native "../native-harness-loop/" "How the native harness runs a task"
    click acp "../acp/" "How Garuda drives another harness over ACP"
    click service "../flow-engine/" "How a flow runs, step by step"
```

## In one paragraph

The SDK adds no second engine. `SoftwareAgent.run` calls the function behind `garuda run`, `Conversation` opens a session the way `garuda chat` does and keeps it open, and `Flows` calls the service behind `garuda flow run`. With `runtime="claude"` or another harness id, the SDK starts that harness over ACP instead of Garuda's own loop. Every run is saved as an ordinary session, so the CLI and the dashboard can read it. Options a harness would silently ignore are refused before anything starts.

**In brief**

- `garuda.sdk` exports `SoftwareAgent` and `Conversation` for agent runs, `Flows` for `garuda.yaml` flows, and typed errors.
- `Flows` calls `FlowExecutionService` and the flow lookups in `garuda/flows/lookup.py`, the code behind `garuda flow run`, `garuda flow resume` and `garuda flow show`, so the CLI and the SDK see and resume the same flow sessions.
- With `runtime="native"` (the default), a run goes through `prepare_agent_run` and `run_agent_task`, the function behind `garuda run`.
- With any other runtime id, the SDK starts an ACP harness through the same registry the CLI uses and sends one prompt per turn.
- Options that a harness would silently ignore (custom tools, `model=`, `mcp_config=`, Docker, `resume=`) are refused before anything launches.
- An ACP result's `success` means the harness ended its turn. It does not mean Garuda checked the work.

## The two objects

```python
import asyncio

from garuda.sdk import Conversation, SoftwareAgent


async def answer(action: str) -> bool:
    print("[approval] denied:", action)
    return False


async def main():
    agent = SoftwareAgent(workspace=".", runtime="claude")
    result = await agent.run("List the Python files and say what each does. Do not edit anything.")
    print(result.success, result.metadata["session_id"])

    conversation = Conversation(workspace=".", runtime="claude", approval_handler=answer)
    try:
        first = await conversation.run("Which function retries the connection?")
        second = await conversation.run("How many attempts does it make by default?")
        print(first.final_message, second.final_message, sep="\n")
    finally:
        await conversation.close()


asyncio.run(main())
```

It prints whether the harness ended its turn and the session id, then the two answers of the conversation. This mirrors `examples/python-sdk/run_agent.py`. `SoftwareAgent` holds settings; each `run` call is a separate session. `Conversation` holds one live session and keeps context between `run` calls until you `close` it. `SoftwareAgent.conversation()` builds a `Conversation` with the agent's settings.

## Before anything runs: validation

Both `run` methods check their inputs first, in this order:

1. Live deltas (`on_delta`) are native-only, and `subagent_deltas=True` needs `on_delta`; either mistake raises `ValueError`.
2. `require_local_workspace` (`garuda/sdk/errors.py`): a local workspace must be an existing directory, or the run raises `WorkspaceMissing` or `WorkspaceNotDirectory`, as the CLI does.
3. `SoftwareAgent.run` checks a `fork` request (`fork` needs `fork_at`, cannot be combined with `resume`, and is native-only).
4. For a non-native runtime, `refuse_unservable_tools` and `refuse_unservable_options` run (`garuda/sdk/errors.py`).

The refusal list exists because an ACP harness runs its own loop, its own model and its own tools. Each of these would be dropped while the run still reported success, so the SDK refuses instead:

| Option | Error | Why |
| --- | --- | --- |
| `extra_tools`, `register_tool`, `load_project_tools=True` | `ToolsUnsupportedOnRuntime` | the harness never sees Garuda's in-process tools |
| `model`, `reasoning_model`, `collection_model`, `model_binding`, a non-default `agent` | `OptionsUnsupportedOnRuntime` | the harness uses its own configured model and agent |
| `mcp_config` | `OptionsUnsupportedOnRuntime` | Garuda does not forward MCP servers to a harness |
| `mode` other than `standard` or `interactive` | `OptionsUnsupportedOnRuntime` | `eval` and `rigorous` gates exist only in the native harness; `readonly` would run wider than asked |
| `workspace_kind`, `docker_image`, `docker_host` | `OptionsUnsupportedOnRuntime` | the SDK runs the harness on this host in the local workspace |
| `resume`, `resume_all_projects`, `events` on `SoftwareAgent.run` | `OptionsUnsupportedOnRuntime` | each ACP run is a fresh harness session |

An unknown runtime id raises `UnknownRuntime`. A runtime disabled in your global settings is refused by the registry.

## The native path

```mermaid
flowchart TD
    A[SoftwareAgent.run] --> B[prepare_agent_run]
    B --> C[run_agent_task]
    C --> D[lease, session record, approval broker]
    D --> E[environment]
    E --> F[agent loop: agent.run]
    F --> G[finish: outcome, delta, release lease]
```

### `SoftwareAgent.run`

1. **Resolve the agent.** `prepare_agent_run` (`garuda/agents/setup.py`) turns the agent name into a full plan: the profile, the config, a `PermissionEngine`, the tool list, the agent, an MCP manager, and the models. Model precedence is the same as the CLI: explicit, then environment, then route, profile, project, global, built-in. A live model object passed as `model=` is kept by identity for this run.
2. **Run it.** The SDK calls `run_agent_task` in `garuda/interfaces/runner.py`, the same function behind `garuda run`. From here the run is identical to a CLI run: the workspace lease is taken before any environment exists (a second writer on the same workspace raises `LeaseConflictError`), the session is recorded, and the agent loop runs. See [How the native harness runs a task](native-harness-loop.md).
3. **Approvals.** `SoftwareAgent` takes no approval handler. In `run_agent_task`, a run with no handler has every "ask" decision denied at once and audited, instead of waiting for a timeout. Use `Conversation(approval_handler=...)` when you need to answer asks.
4. **Result.** You get an `AgentResult` with `success`, `final_message`, `turns` and `metadata`.

Passing `resume="latest"` (or a session id or prefix) seeds the run with a saved session's conversation, exactly as `garuda run --resume <session> -t <task>` does. `fork` with `fork_at` starts a context-only fork at a saved message index; files and processes are not restored.

### `Conversation` on the native runtime

A conversation keeps its session open between turns, so it uses the shared session lifecycle directly instead of `run_agent_task`.

1. **First turn.** `AgentSession.create` (`garuda/interfaces/session.py`) resolves the agent once, through the same `prepare_agent_run`, and passes your `approval_handler` into the permission setup. Runtime selection is checked first, before any environment is created.
2. **Open once.** `session_service.open_session` (`garuda/interfaces/session_service.py`) runs the steps every native entry point shares, in this order: capacity, then the workspace lease, then the session record and baseline, then the approval broker, then the environment. A refused lease leaves no session record. The lease is held for the conversation's whole life.
3. **Each turn.** `agent.run` is called with the session's model, tools, config, events and permissions, plus a checkpoint callback that saves messages after the turn. One turn runs at a time: a second `run` while a turn is active raises `RuntimeError`.
4. **Close.** `close` cancels any active turn, closes the agent session, then closes the live session: background processes are reaped, the environment is torn down, the outcome is persisted, and the lease is released last. If a background process cannot be proven dead, the session is quarantined and the lease stays held.

Cancelling the task that awaits `run` cancels the turn and waits for it to settle before the cancellation propagates.

## The ACP path

### `SoftwareAgent.run` with `runtime="claude"`

`SoftwareAgent._run_acp` does one turn, in this order:

1. `acp_adapter_for_workspace` (`garuda/interfaces/runtime_cli.py`) resolves the runtime through the shared registry and builds an `AcpRuntime`. Unknown and disabled ids fail here.
2. An approval handler is installed from the session broker with no human answerer. Every permission request the harness sends is denied immediately and audited, as in a headless `garuda run --runtime claude -t "..."`.
3. The session is recorded with model `acp:<runtime>` and agent `<runtime>`, so the record shows that the harness ran, not a native model. For a local workspace, a baseline of the workspace is captured.
4. `adapter.start` launches the harness, `adapter.secure_mode()` checks its permission mode, and `adapter.prompt(task)` sends the task.
5. In a `finally` block, the adapter is closed and the turn's usage report is recorded, whatever the outcome.
6. The message events of the turn are joined into `final_message`, and the session is finished.

If the turn raises (including cancellation or timeout), the session is marked `failed` or `cancelled` with `verified: false`. It is never left `running`.

### `Conversation` with an ACP runtime

The conversation keeps one adapter, one harness process and one harness session across turns.

1. **First turn.** Garuda starts the adapter, secures its mode, captures the baseline, and creates an `ApprovalBroker` with a fresh `PermissionEngine`. Your `approval_handler` becomes the broker's answerer; with none, every request is denied. A background task watches the event trail for `approval_request` events and sends each decision back with `permission_response`. A handler that raises counts as a denial.
2. **Each turn.** `prompt` runs one ACP turn. The new events are appended to the conversation's trail (`conversation.trail()`), and usage is recorded even when the turn fails.
3. **Switching harness.** `switch_runtime("codex")` runs the transactional handoff in `garuda/runtime/handoff.py`: pause the current harness, compile a handoff package, start the target, deliver the package as a prompt, and attach the new tenure to the same session record. Switching from a native conversation to ACP is refused.
4. **Close.** The approval task is stopped, the harness process is closed, and the record is finished with `success`, `failed` or `cancelled` and `verified: false`.

A start that fails or is cancelled closes the half-started adapter and settles the record, so the next turn starts a fresh harness.

## Flows

`Flows` (`garuda/sdk/flows.py`) is the SDK face of `garuda flow run`, `garuda flow resume` and `garuda flow show`. It holds no engine of its own.

```python
import asyncio

from garuda.sdk import Flows


async def main():
    run = await Flows(".").start("plan-build-review", "Add a /health endpoint")
    async for event in run.events():
        print(event.kind, event.step or "", event.code or "")
    result = await run.wait()
    print(result.state, result.stop.code if result.stop else "")


asyncio.run(main())
```

Use this shape when a program should start a flow and follow it step by step; it prints one line per event, then the flow's recorded state and stop code.

1. **Start.** `Flows.start` checks the task and the workspace, then calls `FlowExecutionService.run` with `wait_for_quota=True`, the same call the CLI makes. Anything the CLI would report as `Error: CODE: message` is raised as a `FlowRefused` with that code (`_refusal`): `FlowConfigInvalid` for a refused `garuda.yaml`, a plain `FlowRefused` for an unknown flow name (`flow.unknown`) or missing roles (`flow.missing_roles`).
2. **Admission.** The flow runs as a task on your event loop. `start` returns a `FlowRun` as soon as the engine admits the flow (`FlowRunner.on_started`), before the first step, so `flow_id` is known early. Cancelling `start`, `run` or `resume` before it returns cancels the flow it was starting and waits for the engine to settle it: no step runs afterwards, and an admitted flow is recorded interrupted with its lease released.
3. **Events.** While the flow runs, a watcher reads the flow's journal about five times a second (`POLL_INTERVAL`) and turns each new intent line into `step_started` and each receipt line into `step_finished`. A wait in place sends `paused`: with code `flow.quota_wait` when a checked flow waits out a Claude usage limit, and with code `flow.infra_wait` when a flow waits out a network, provider or harness-crash failure; `reset_at` is when it continues. An `async` `on_event` callback is awaited one event at a time, in order, and `wait()` returns only after it was given `finished`. A callback that raises is detached; the flow goes on.
4. **Result.** `FlowResult` is read back from the flow session's record and receipts (`_recorded`); nothing is inferred. A flow that started and then stopped is a result with `stop` set, not an exception.
5. **Resume.** `Flows.resume` resolves the flow the way the CLI does (an unknown flow session raises `FlowNotFound`) and calls `FlowExecutionService.resume`. A completed flow, a stop that cannot continue, and a flow whose launched step never settled (`flow.quarantined`, `flow.interrupted_unsettled`) raise `FlowNotResumable`: start a new flow. Other refusals (`flow.resume_quota_wait`, `flow.recovery_required`, `flow.operation_managed`) stay plain `FlowRefused`: act or wait, then resume again.
6. **Cancel.** `FlowRun.cancel()`, or cancelling `wait()`, cancels the flow's task. The engine handles it as it handles SIGTERM for `garuda flow run`: a step whose processes are proved gone gets a resumable `flow.interrupted` stop, otherwise the step is quarantined. See [How a flow runs, step by step](flow-engine.md#8-stops).

`Flows.get`, `Flows.trajectory` and `Flows.list_flows` only read (`garuda/flows/lookup.py`); `trajectory` returns exactly what `garuda flow show FLOW --json` prints.

A flow with `isolation: worktree` reports its worktree through Garuda's logger (`open_session` in `garuda/interfaces/session_service.py`). The SDK writes nothing to your program's stderr.

## What the session record looks like

Every SDK run, native or ACP, writes an ordinary session record, so the CLI can read it:

```bash
garuda sessions show <session-id>
```

An ACP run's record carries `model: acp:claude`, the mode the harness was confirmed to run in (`acp_mode`), and the usage the harness reported.

## Why it works this way

- **One path, not two.** The SDK calls the same `run_agent_task`, `open_session` and adapter code as the CLI. Leases, approvals, baselines and session records behave the same whichever way you start a run.
- **Refuse rather than drop.** Each refusal in `garuda/sdk/errors.py` names an option that a harness would ignore while still reporting success. Failing early is safer than a run that silently did something other than what you asked.
- **Fail closed on approvals.** Without a handler, nobody is there to say yes, so the answer is no, and it is audited. A harness never hangs waiting for an answer that cannot come.
- **Honest results.** `success` on an ACP result means the harness ended its turn. Proof that the work is right comes from checks, not from the SDK.

## Next steps

<div class="grid cards" markdown>

-   :material-language-python: **Start using the SDK**

    ---

    Install, a first program, and a table of what the SDK can and cannot do.

    [:octicons-arrow-right-24: Python SDK overview](../sdk/index.md)

-   :material-robot-outline: **Run the harness from Python**

    ---

    `SoftwareAgent` arguments, `run()` parameters and the result.

    [:octicons-arrow-right-24: Run the harness](../sdk/harness.md)

-   :material-sitemap-outline: **Run workflows from Python**

    ---

    `Flows`: start, follow, read and resume `garuda.yaml` flows, with typed errors.

    [:octicons-arrow-right-24: Run workflows from Python](../sdk/workflows.md)

-   :material-code-braces: **Copy a complete program**

    ---

    Small scripts for one task, a conversation, a custom tool, an external harness and a flow.

    [:octicons-arrow-right-24: SDK examples](../sdk/examples.md)

</div>

Also: [How the native harness runs a task](native-harness-loop.md) (what `agent.run` does), [How Garuda drives another harness over ACP](acp.md) (what the adapter does with each turn), [How sessions are recorded and resumed](sessions.md) (what `resume=` reads) and [How a tool call gets screened](permissions.md) (where `approval_handler` answers come in).
