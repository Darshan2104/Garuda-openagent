# Run the harness from Python

`SoftwareAgent` runs one task on Garuda's native harness (or, with `runtime=`, on an external harness) and returns an `AgentResult`: it is the Python form of `garuda run`.

## Before you start

- Garuda installed in the Python environment your program runs in; see the
  [SDK overview](index.md#before-you-start).
- For the native harness: a provider API key for the model you choose, or a
  [local model alias](../harness/models.md#use-a-local-model) with `api_base`.
  A model with neither is refused before any request
  (`model.credential_missing`).
- A directory to work in. A local workspace is edited in place, so commit
  your work first.

## Quick example

Use `SoftwareAgent` for one task with a result your code reads: a summary, a
fix, a JSON report.

```python title="explain.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", model="openrouter/openai/gpt-4o-mini")
    result = await agent.run("Find the function that parses dates and explain it")
    if result.success:
        print(result.final_message)
    else:
        print("stopped:", result.metadata.get("error_code"), result.final_message)


asyncio.run(main())
```

It prints the agent's explanation, or `stopped:` with the error code and the
reason when the run did not finish. For several turns in one session, use a
[conversation](conversations.md).

## When to use it

Use it for one task with a result your code reads. Each call is one session;
for a follow-up that depends on the previous answer, use a
[conversation](conversations.md) or `resume=`.

## Constructor arguments

`SoftwareAgent(...)` takes only keyword-friendly arguments; nothing starts
until `run()`.

| Argument | Default | Meaning |
|---|---|---|
| `workspace` | `"."` | The directory the agent works in. Checked at `run()`: a missing path raises `WorkspaceMissing`, a file `WorkspaceNotDirectory` |
| `model` | the built-in default | Reasoning model as a LiteLLM `provider/model` string. Leaving the default lets `GARUDA_REASONING_MODEL`, `GARUDA_MODEL` and your model bindings choose, as the CLI does |
| `reasoning_model` | `None` | Same as `model`; set one of them |
| `collection_model` | `None` | Optional cheaper model for bounded read-only investigation (needs collection enabled in trusted settings) |
| `no_collection` | `False` | Turn the collection model off for this agent |
| `model_binding` | `None` | Name of a model binding from `~/.agent/settings.yaml` |
| `agent` | `"build"` | An agent name (`build`, `plan`, `explore`, `reviewer`, your own), a mapping (an inline definition) or an `AgentSpec`. A mapping or spec is resolved once and frozen for this instance |
| `agents_dir` | `None` | Extra directory of agent definitions |
| `mode` | `None` (the agent's own) | Run posture: `interactive`, `standard` (same as `interactive`), `readonly`, `eval` or `rigorous` |
| `mcp_config` | `None` | Path to an explicit MCP configuration file |
| `extra_tools` | `None` | A list of custom tools; same as calling `register_tool` for each |
| `load_project_tools` | `None` | `True` imports `.agent/tools/*.py` (runs repository code) |
| `workspace_kind` | `"local"` | `local`, `sandbox`, `tmux`, `docker` or `remote` |
| `docker_image` | `"ubuntu:22.04"` | Image for `docker` and `remote` |
| `docker_host` | `None` | Remote Docker host for `remote` |
| `runtime` | `"native"` | `native`, or a harness id such as `claude` or `codex`; see [Run an external harness](external-harness.md) |
| `store` | `None` | A session store; leave unset to use Garuda's normal sessions directory |

`agent.register_tool(tool, replace=False)` adds a tool to this instance only;
a second tool with the same name raises `ValueError` unless `replace=True`. See
[AgentSpec and custom tools](agentspec-and-tools.md).

`agent.conversation()` opens a [conversation](conversations.md) with the same
settings.

## `await agent.run(task, ...)`

| Parameter | Default | Meaning |
|---|---|---|
| `task` | required | The task text |
| `events` | `None` | An `EventStore` to record into; pass one to watch events as they happen (see [Events, streaming and errors](events-and-errors.md)) |
| `resume` | `None` | Continue a saved session: an id, unique prefix or `"latest"` (this workspace's newest) |
| `resume_all_projects` | `False` | With `resume="latest"`, take the newest session from any project |
| `fork` | `None` | Start a new session from a saved native session's context (no files or processes are restored). Needs `fork_at`, and cannot be combined with `resume` |
| `fork_at` | `None` | With `fork`, keep messages through this zero-based index |
| `on_delta` | `None` | A sync or async callable that receives live model text while each call streams |
| `subagent_deltas` | `False` | With `on_delta`, also receive subagents' deltas, labelled by `source`, `agent` and `depth` |

Each call is one session. Two calls on one agent are two separate sessions;
use `resume=` or a conversation to carry context.

## The result

`run()` returns an `AgentResult`:

| Field | Meaning |
|---|---|
| `success` | `True` when the run finished as complete. On the native harness the completion gate accepted it; on an external harness it only means the harness ended its turn |
| `final_message` | The final answer, or the reason the run stopped |
| `turns` | Model turns used |
| `messages` | The conversation as `Message` objects (empty on an external harness) |
| `output` | The validated structured result when the agent has an output schema, else `None` |
| `metadata` | A dict; see below |

On the native harness `metadata` holds:

| Key | Meaning |
|---|---|
| `session_id` | The saved session's id |
| `events` | Every event of the run, as dicts |
| `usage` | Token totals |
| `mode` | The run posture used |
| `metrics` | Timing and per-model metrics |
| `side_effects` | Workspace mutations the run recorded |
| `completion_gate` | Whether the verifier ran and its `self_check` (`passed`, `failed`, `no_evidence` or `None`) |
| `error_code` | Why a failed run stopped, when there is one |
| `acceptance` | Acceptance-contract criteria in `eval` and `rigorous` modes |
| `output_contract` | Present when the agent declares an output schema |
| `workspace_delta` | The workspace changes the run made, when they could be captured |

On an external harness, `metadata` holds `runtime`, `api` and `session_id`.

!!! note "A failed run is a result, not an exception"
    A run that starts and then fails (turn limit, deadline, model error)
    returns an `AgentResult` with `success=False`. Exceptions are for runs
    that could not start; see
    [Typed errors](events-and-errors.md#typed-errors).

## Modes, permissions and approvals

The agent definition sets the permission mode. `build` uses `smart`: reads are
allowed, and actions that need a decision (most shell commands, risky edits)
**ask**. `SoftwareAgent` has no one to ask, so every ask is **denied at once**
and recorded in the session, as in a headless `garuda run`. To answer asks in
code, use a [conversation](conversations.md) with `approval_handler=`. For a
run that must not edit, pass `mode="readonly"` or `agent="explore"`.

`mode="eval"` and `mode="rigorous"` add the native completion gates: the run
must show evidence before it may finish. See [Permissions](../harness/permissions.md).

## Budgets

`SoftwareAgent` has no `max_turns` or deadline argument. Narrow the agent
definition instead. Use this when a task must stop after a set number of
turns or minutes:

```python title="bounded.py"
import asyncio

from garuda.sdk import AgentSpec, SoftwareAgent


async def main():
    spec = AgentSpec.load("build", workspace=".").narrow(
        limits={"max_turns": 30, "deadline_sec": 900})
    result = await SoftwareAgent(workspace=".", agent=spec).run(
        "Fix the failing test in tests/test_retry.py")
    print(result.success, result.turns, result.metadata.get("error_code"))


asyncio.run(main())
```

It prints whether the run finished, the turns it used, and the error code when
a limit stopped it. Token and dollar caps (`--max-run-tokens`,
`--max-run-cost-usd`) exist only on the CLI.

## Examples

### Read-only question

Use this when the agent must not change anything: with `mode="readonly"` it
may read the workspace but not edit it.

```python title="ask.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", mode="readonly")
    result = await agent.run("Where is the retry logic, and how many attempts does it make?")
    print(result.final_message)
    print("session:", result.metadata["session_id"], "turns:", result.turns)


asyncio.run(main())
```

It prints the answer, then the session id and the turn count.

### Continue a saved session

Use this when a second task depends on what the first one found. `resume=`
seeds the new run with the saved session's conversation.

```python title="follow_up.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".")
    first = await agent.run("Find the function that parses dates and explain it")
    print(first.final_message)

    second = await agent.run("Add a test for the edge case you described",
                             resume=first.metadata["session_id"])
    print(second.final_message)


asyncio.run(main())
```

It prints the explanation, then the agent's report on the test it added.

### Run untrusted work in Docker

Use this when the agent will run commands you do not trust on your machine.
It needs Docker running.

```python title="in_docker.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", workspace_kind="docker", docker_image="python:3.12")
    result = await agent.run("Run the test suite and report which tests fail")
    print(result.final_message)


asyncio.run(main())
```

It prints the agent's report. See [Workspaces](../harness/workspaces.md) for
what each workspace kind isolates.

## Limits and gotchas

!!! warning "`success` is not verification"
    There is no `--check` in the SDK for a single run. Run your tests yourself
    after the run, or use a [flow](workflows.md) with `checks=`.

!!! warning "A local workspace is edited in place"
    There is no automatic Git branch. Commit first, or use
    `workspace_kind="docker"` for untrusted work.

- Two runs that edit the same workspace at once are refused by the workspace
  lease.
- `on_delta` and `fork` work on the native harness only.

## Next steps

<div class="grid cards" markdown>

-   :material-forum-outline: **Conversations**

    ---

    Several turns in one session, and approvals answered in code.

    [:octicons-arrow-right-24: Conversations](conversations.md)

-   :material-tune-variant: **AgentSpec and custom tools**

    ---

    Narrow an agent for one call, get JSON back, add your own tool.

    [:octicons-arrow-right-24: AgentSpec and custom tools](agentspec-and-tools.md)

-   :material-pulse: **Events, streaming and errors**

    ---

    Watch a run as it works and handle refusals.

    [:octicons-arrow-right-24: Events, streaming and errors](events-and-errors.md)

-   :material-code-braces: **Examples**

    ---

    Complete programs to copy.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

Also: [Models](../harness/models.md), [Modes](../harness/modes.md#run-modes), [Workspaces](../harness/workspaces.md), [CLI reference: `garuda run`](../reference/cli.md#garuda-run).
