# AgentSpec and custom tools

An `AgentSpec` is one agent definition you load, inspect and narrow before a run; a custom tool is a small Python class the native agent can call.

You load a spec by name or file and **narrow** it (fewer turns, fewer tools, a
tighter permission mode) before handing it to `SoftwareAgent`. A custom tool
is registered on one `SoftwareAgent`.

!!! note "Native harness only"
    Both work on the native harness only. An external harness uses its own
    agent and tools, so they are refused there.

## Before you start

- Garuda installed in the Python environment your program runs in; see the
  [SDK overview](index.md#before-you-start).
- A provider API key or local model: these examples run on the native harness.

## When to use it

- Your program needs the same agent `garuda run --agent NAME` uses, with a
  tighter limit for this call.
- You want validated JSON back from an agent with an output schema.
- The agent needs a capability no built-in or MCP tool has.

## Quick example

Use this to run the packaged read-only `explore` agent with a tighter turn
limit for one call.

```python title="explore_briefly.py"
import asyncio

from garuda.sdk import AgentSpec, SoftwareAgent


async def main():
    spec = AgentSpec.load("explore", workspace=".").narrow(limits={"max_turns": 12})
    result = await SoftwareAgent(workspace=".", agent=spec).run("Where is the config loaded?")
    print(result.final_message)


asyncio.run(main())
```

It prints the agent's answer; the run stops after at most 12 model turns.

## Build an `AgentSpec`

| Call | Resolves |
|---|---|
| `AgentSpec.load(name, workspace=".", agents_dir=None)` | A named agent (`build`, `garuda/explore`, `project/x`, your own) exactly as `garuda run --agent NAME` does |
| `AgentSpec.from_file(path, workspace=".", agents_dir=None)` | A definition file. A file inside the workspace is still project content: it gains no extra trust |
| `AgentSpec.from_dict(document, workspace=".", agents_dir=None, *, name="inline")` | An inline definition. `extends` works; it cannot point at instruction or schema files |

You can also pass a mapping straight to `SoftwareAgent(agent={...})`; it is
resolved with `from_dict`. An unknown name or missing file raises
`AgentNotFound` (code `agent.not_found`).

Use an inline definition when the agent is specific to one program and not
worth a file:

```python title="inline_agent.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    agent = SoftwareAgent(workspace=".", agent={
        "extends": "garuda/explore",
        "limits": {"max_turns": 20},
        "instructions": {"text": "Answer in bullet points."},
    })
    result = await agent.run("What does each top-level directory contain?")
    print(result.final_message)


asyncio.run(main())
```

It prints a bulleted answer.

## Inspect it

| Member | Gives |
|---|---|
| `spec.name` | The agent's name |
| `spec.digest` | A hash identifying exactly this definition and any narrowing; it is recorded in the session |
| `spec.narrowed` | The narrowings applied, as `(path, value)` pairs |
| `spec.source_path` | The file it came from, or `None` |
| `spec.show()` | The same dict as `garuda agent show NAME --json` |
| `spec.prompt()` | The same dict as `garuda agent prompt NAME --json` |

A spec is immutable: every accessor returns a copy, so two runs never share a
mutable definition.

## Narrow it

`spec.narrow(**sections)` returns a **stricter** copy. Each argument is a
section of the [agent definition](../harness/agent-definitions.md) with the
values to tighten. This script narrows `build` four ways and prints what was
applied, without calling a model:

```python title="narrow.py"
from garuda.sdk import AgentSpec

spec = AgentSpec.load("build", workspace=".").narrow(
    limits={"max_turns": 40, "deadline_sec": 1200},
    tools={"remove": ["bash", "web_fetch"]},
    permissions={"mode": "readonly"},
    instructions={"text": "Only touch files under src/."},
)
print(spec.name, spec.digest)
for path, value in spec.narrowed:
    print(path, "=", value)
```

```text title="What you should see"
build 56105bdc2bac1d885cc1020256dc2e97513ee3b95ba7cf211dbf6535bfc0585b
limits.max_turns = 40
limits.deadline_sec = 1200
tools.remove = ["bash", "web_fetch"]
permissions.mode = "readonly"
instructions.text = "Only touch files under src/."
```

The first line is the agent's name and digest (the digest changes with the
definition and the Garuda version); the rest is one line per narrowing. Pass
`spec` to `SoftwareAgent(agent=spec)` to run it.

| Allowed narrowing | Rule |
|---|---|
| `limits.max_turns`, `limits.deadline_sec`, `model.max_output_tokens`, `context.max_tokens`, … | May only go down |
| `permissions.mode` | May only get stricter (`yolo` → `auto` → `smart` → `readonly`) |
| `permissions.rules` | May only add `deny`/`ask` or make a rule stricter |
| `tools.remove`, `tools.preset` (`read-only` or `none`) | May only remove tools |
| `tools.mcp`, `tools.subagents`, `skills.include` | May only keep a subset |
| `completion.verifier`, `completion.acceptance_contract` | May only be turned on |
| `instructions.text` | Appended to the existing instructions |

Anything that would widen authority, and any field not listed, raises
`AgentSpecError` with code `agent.narrow_refused`.

## Get structured JSON back

Use this when your program needs data, not prose. Give the agent an output
schema file and read `result.output`:

```yaml title=".agent/agents/api-summary.yaml"
version: 1
extends: garuda/explore
description: List the public functions of a package as JSON
output:
  schema: schemas/api-summary.json
```

```python title="api_summary.py"
import asyncio

from garuda.sdk import AgentSpec, SoftwareAgent


async def main():
    spec = AgentSpec.load("api-summary", workspace=".")
    result = await SoftwareAgent(workspace=".", agent=spec).run("List the public functions in src/calc")
    print(result.output)  # the validated value, e.g. {'functions': [...]}; None if invalid


asyncio.run(main())
```

The agent must finish with a `result` that matches the schema; a wrong shape
gets at most two repair turns, then the run fails with `agent.output_invalid`.
A valid shape is not proof the content is right. The schema lives in a file,
so an inline `from_dict` definition cannot declare one.

## Write a custom tool

A tool is any object with `name`, `description`, `parameters` (a JSON Schema
for its arguments) and an async `execute(arguments, env, ctx)` that returns a
`ToolResult`. Set `effect` so restricted policies know what it does.

Use a custom tool when the agent needs a capability no built-in or MCP tool
has. This one counts words in a file:

```python title="word_count.py"
import asyncio

from garuda.sdk import SoftwareAgent
from garuda.tools.protocol import ToolEffect
from garuda.types import ToolResult


class WordCountTool:
    name = "word_count"
    description = "Count the words in a text file in the workspace."
    effect = ToolEffect.READ_ONLY
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "File to count"}},
        "required": ["path"],
    }

    async def execute(self, arguments, env, ctx):
        try:
            text = await env.read_file(arguments["path"])
        except FileNotFoundError:
            return ToolResult(tool_call_id="", content="no such file", is_error=True)
        return ToolResult(tool_call_id="", content=f"{len(text.split())} words")


async def main():
    agent = SoftwareAgent(workspace=".")
    agent.register_tool(WordCountTool())
    result = await agent.run("How many words are in README.md?")
    print(result.final_message)


asyncio.run(main())
```

| Part | Meaning |
|---|---|
| `name` | The name the model calls. Must be unique on this agent |
| `description` | What the model reads to decide when to call it |
| `parameters` | JSON Schema of the arguments |
| `effect` | `ToolEffect.READ_ONLY`, `EXTERNAL_READ`, `MUTATING`, `EXTERNAL_SIDE_EFFECT` or `UNKNOWN` (the default when missing) |
| `execute(arguments, env, ctx)` | `arguments` is the parsed dict; `env` is the workspace environment (`await env.read_file(path)`, `await env.write_file(path, content)`, …); `ctx` is a `ToolContext` with `session_id` and the run's settings |
| `ToolResult(tool_call_id="", content=..., is_error=False, metadata={}, images=[])` | What the model sees. Garuda fills in `tool_call_id`. `images` is a list of image data URIs for a vision-capable model to look at |

The script prints the agent's answer, which it got by calling `word_count`.

A registered tool is kept even when the agent definition lists its own
`tools`. It goes through the same permission checks as built-in tools.

### Test a tool without a model

Call `execute` directly. Save the class above as `word_count.py`, then:

```python title="try_tool.py"
import asyncio

from garuda.tools.protocol import ToolContext
from garuda.workspace.local import LocalEnvironment

from word_count import WordCountTool


async def main():
    result = await WordCountTool().execute(
        {"path": "README.md"}, LocalEnvironment("."), ToolContext(session_id="test"))
    print(result.content)


asyncio.run(main())
```

It prints the count in the form `N words`, and no model is called. (Put the
`asyncio.run(main())` line of `word_count.py` under
`if __name__ == "__main__":` so that importing it does not start a run.)

## Limits and gotchas

!!! warning "Project tools run repository code"
    Project tools in `.agent/tools/*.py` (`load_project_tools=True`) run
    repository code on import; enable them only for repositories you trust.

- Custom tools and `load_project_tools=True` are refused on an external
  harness with `ToolsUnsupportedOnRuntime`.
- `register_tool` affects only that `SoftwareAgent` and the conversations
  opened from it afterwards.

## Next steps

<div class="grid cards" markdown>

-   :material-file-cog-outline: **Agent definitions**

    ---

    Every section of the file an `AgentSpec` loads.

    [:octicons-arrow-right-24: Agent definitions](../harness/agent-definitions.md)

-   :material-language-python: **Python tools**

    ---

    Project tools in `.agent/tools/`, for the CLI and the SDK.

    [:octicons-arrow-right-24: Python tools](../harness/python-tools.md)

-   :material-code-json: **Tutorial: structured JSON output**

    ---

    A schema, an agent and a script, step by step.

    [:octicons-arrow-right-24: Get structured JSON back](../use-cases/customize.md#get-structured-json-back)

-   :material-code-braces: **Examples**

    ---

    A read-only review with JSON output, and a Git log tool.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

Also: [Run the harness](harness.md).
