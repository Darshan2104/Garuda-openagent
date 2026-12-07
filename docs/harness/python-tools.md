# Custom Python tools

Write your own tools in Python. A tool is a small class with a name, a
description, a JSON Schema for its arguments and an async `execute` method.
Put it in `.agent/tools/` and opt in, or register it from Python with the SDK.

## When to use it

No built-in tool or [MCP server](mcp.md) does what you need, and the job is
easier as a few lines of Python than as a shell command the agent must
remember.

## Quick example

Create `.agent/tools/word_count.py`:

```python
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
        text = await env.read_file(arguments["path"])
        return ToolResult(tool_call_id="", content=f"{len(text.split())} words")


TOOLS = [WordCountTool]
```

Opt in for one run:

```bash
garuda run --load-project-tools -t "How many words are in README.md?"
```

## How to use it

### The tool class

| Attribute | Meaning |
|---|---|
| `name` | The name the model calls. Reusing a built-in name replaces that tool for this run |
| `description` | What the tool does and when to use it; the model reads this |
| `parameters` | JSON Schema of the arguments object |
| `effect` | The broadest effect a call may have: `READ_ONLY`, `EXTERNAL_READ`, `MUTATING`, `EXTERNAL_SIDE_EFFECT` or `UNKNOWN` |
| `async execute(arguments, env, ctx)` | Do the work and return a `ToolResult` |

- `env` is the workspace environment. Use it (`env.read_file`, `env.execute`
  and the like) rather than opening files directly, so the tool works in
  Docker and remote workspaces too.
- `ctx` carries the session id and run context.
- Return `ToolResult(tool_call_id="", content=..., is_error=True)` for a
  failure the model should see and recover from.
- Declare `effect` honestly. It is metadata, not proof: it decides, for
  example, whether `tools.preset: read-only` and collection workers can use
  the tool, but Garuda cannot check it.

### How a module exposes tools

Garuda imports every `.agent/tools/*.py` (and `.garuda/tools/*.py`) file whose
name does not start with `_`. A module can expose tools in any of three ways:

- `TOOLS`: a list of tool instances or classes;
- `get_tools()`: a function returning instances;
- `register(registry)`: a function that registers tools into the registry it
  is given.

A module that fails to import is logged and skipped. When two files define the
same name, the first (in file-name order) wins. Garuda logs the names it
loaded.

### Opting in

Importing a module **runs its code**, so a repository can never turn this on
by itself:

| Scope | How |
|---|---|
| One run | `garuda run --load-project-tools` |
| Every project | `load_project_tools: true` in your global `~/.agent/settings.yaml` |

A `load_project_tools` key in a project's own settings is ignored.

### Agents and your tools

Tools you load explicitly are added to the agent's tool list even when its
`tools:` list does not name them; listing a tool's name in `tools.remove`
still drops it. Permission rules, hooks and the read-only mode apply to them
like any other tool: give a tool `READ_ONLY` effect and it is still screened by
name with `permissions.rules.tools`.

### From Python

The SDK registers tools without `.agent/tools/`:

```python
from garuda import SoftwareAgent

agent = SoftwareAgent(workspace=".")
agent.register_tool(WordCountTool())
```

See [AgentSpec and custom tools](../sdk/agentspec-and-tools.md) for the SDK side.

## In a workflow

Custom tools are native-harness tools. A native role with project tools
enabled in your global settings gets them in a flow step; an external harness
does not. See [Workflows](../workflows/index.md).

## Limits and gotchas

- A project tool runs with your user's rights on the host, whatever the
  workspace kind. Review `.agent/tools/` before opting in for a cloned
  repository.
- Project hooks have the same trust rule, with `trust_project_hooks: true`
  ([Hooks](hooks.md#project-hooks)).
- A tool's output is subject to the same size limits as built-in tools; large
  output is buffered ([Context](context.md#large-tool-output)).

## See also

- [CLI reference: `garuda run`](../reference/cli.md#garuda-run),
  [Configuration reference](../reference/configuration.md)
- Tutorial: [Add your own Python tools](../use-cases/customize.md#add-your-own-python-tools)
- [Built-in tools](tools.md), [MCP servers](mcp.md), [Permissions](permissions.md)
