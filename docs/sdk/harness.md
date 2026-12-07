# Run the harness from Python

`SoftwareAgent` runs one task on Garuda's native harness (or, with
`runtime=`, on an external harness) and returns an `AgentResult`. It is the
Python form of `garuda run`.

## When to use it

Use it for one task with a result your code reads: a summary, a fix, a JSON
report. For several turns in one session, use a
[conversation](conversations.md).

## Quick example

```python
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

The native harness needs a provider API key for the model you choose, or a
[local model alias](../harness/models.md#use-a-local-model) with `api_base`. A model with neither
is refused before any request (`model.credential_missing`).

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

## `await agent.run(task, ...)`

| Parameter | Default | Meaning |
|---|---|---|
| `task` | required | The task text |
| `events` | `None` | An `EventStore` to record into; pass one to watch events as they happen (see [Events, streaming and errors](events-and-errors.md)) |
| `resume` | `None` | Continue a saved session: an id, unique prefix or `"latest"` (this workspace's newest) |
| `resume_all_projects` | `False` | With `resume="latest"`, take the newest session from any project |
| `fork` | `None` | Start a new session from a saved native session's context (no files or processes are restored) |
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
definition instead:

```python
from garuda.sdk import AgentSpec, SoftwareAgent

spec = AgentSpec.load("build", workspace=".").narrow(limits={"max_turns": 30, "deadline_sec": 900})
agent = SoftwareAgent(workspace=".", agent=spec)
```

Token and dollar caps (`--max-run-tokens`, `--max-run-cost-usd`) exist only on
the CLI.

## Limits and gotchas

- `success` is not verification. There is no `--check` in the SDK; run your
  tests yourself after the run.
- A local workspace is edited in place, with no automatic Git branch. Commit
  first, or use `workspace_kind="docker"` for untrusted work.
- Two runs that edit the same workspace at once are refused by the workspace
  lease.
- `on_delta` and `fork` work on the native harness only.

## See also

- [Conversations](conversations.md), [Events, streaming and errors](events-and-errors.md).
- [Models](../harness/models.md), [Modes](../harness/modes.md#run-modes), [Workspaces](../harness/workspaces.md).
- [CLI reference: `garuda run`](../reference/cli.md#garuda-run).
- [Examples](examples.md).
