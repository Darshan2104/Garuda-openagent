# How tools, skills and MCP servers are loaded

Where an agent's abilities come from, and the order in which Garuda assembles them before the first model call.

```mermaid
flowchart LR
  builtin["Built-in tools: one shared registry"] --> kit["This run's toolkit"]
  own["Your tools: from the SDK, or trusted project modules"] --> kit
  mcp["MCP servers: trusted, and ready within 60 seconds"] --> kit
  skills["Skills: a one-line index"] --> prompt["System prompt and tool list for the first model call"]
  kit --> prompt
  prompt --> each["Each tool call: permission check, hooks, run, reminders"]
  click builtin "../../harness/tools/#the-default-set" "The default tool set"
  click own "../../harness/python-tools/" "Python tools"
  click mcp "../../harness/mcp/" "MCP servers"
  click skills "../../harness/skills/" "Skills"
  click each "../../harness/hooks/#hook-events" "Hook events"
```

## In one paragraph

An agent can do only what its tools let it do, and the tool list is fixed before the first model call. Garuda starts from its built-in tools, adds any tools your program or a trusted project supplies, then starts the configured MCP servers and adds their tools. Skills are different: they are instructions, not tools, and the model sees only a one-line index until it reads a skill's file. Anything a repository supplies (its MCP servers, tool modules, hooks and reminders) stays off until you trust it from your own settings. Around every call sit the permission check and your hooks.

**In brief**

- Built-in tools live in one shared registry. A run that adds its own tools gets a private layer on top, so nothing leaks into other runs.
- Skills are Markdown files. By default the model sees only a one-line index and reads a skill's file when it needs it.
- MCP servers start together behind one 60-second barrier. Their tools are named `mcp__<server>__<tool>`; above ten of them, the model gets a search tool instead of every schema.
- A project's own MCP servers, tool modules, hook commands and reminders do nothing until you trust them from your user-level settings.
- Every tool call passes the permission check, then `before_tool` hooks, then runs; `after_tool` hooks and reminders see the result.

## Step 1: the built-in registry

`garuda/tools/registry.py` defines `ToolRegistry`, a map from tool name to tool object. When the `garuda.tools` package is imported, `_bootstrap_registry` in `garuda/tools/__init__.py` registers every built-in tool (bash, file reads and edits, grep, glob, web fetch, the output-buffer tools, `invoke_subagent`, `task_complete` and others) into one process-wide base registry.

Built-in tools are stateless, so one copy can serve every run in the process. That matters for long-lived processes such as `garuda serve` or an evaluation batch, where many runs share one Python interpreter.

A tool is any object with a `name`, a `description`, a JSON-schema `parameters` block and an async `execute(arguments, env, ctx)` method (`garuda/tools/protocol.py`). Each tool also declares an `effect`: `read_only`, `external_read`, `mutating`, `external_side_effect` or `unknown`. A tool that declares nothing is treated as `unknown`, which restricted runs refuse.

## Step 2: the per-run toolkit

`build_toolkit` in `garuda/tools/__init__.py` turns an agent's tool list into the tools one run will expose. In order:

1. **Choose the registry.** With no extra tools, the run reads the shared base directly. When the caller passes custom tools (for example from the SDK) or the run loads project tools, Garuda creates a *layer*: a fresh `ToolRegistry` that reads through to the base. Additions go into the layer only.
2. **Select by name.** The agent definition's `tools:` list picks tools from the registry. With no list, every tool is selected except those marked opt-in or explicit-only. Unknown names are skipped.
3. **Keep explicit tools.** A tool the caller handed in is kept even when the agent's `tools:` list does not name it. Registering a tool in code, or opting in to project tools, is already an explicit act.
4. **Add MCP tools.** If any MCP configuration was found, the MCP client manager starts the servers (step 4 below) and their tools are appended.

Project tools are Python modules in `.agent/tools/*.py` (`garuda/tools/project_loader.py`). Importing them runs repository code, so they load only when `load_project_tools` is set in your **user-level** `settings.yaml`, or when a run passes `--load-project-tools`. A `load_project_tools` flag in the project's own settings file is ignored.

## Step 3: skills

A skill is a `SKILL.md` file with YAML front matter (`name`, `description`, optional `allowed-tools`) and a Markdown body. The format matches the Anthropic and OpenCode convention, so existing skill folders work as they are.

`garuda/skills/sources.py` finds skills in three sources, nearest first:

| Source | Where |
| --- | --- |
| `project` | `.agent/skills`, `.garuda/skills`, and any `skills.dirs` the agent lists |
| `user` | a `skills` folder next to your user-level `settings.yaml` |
| `packaged` | a folder inside the Garuda package (none ship today) |

When two sources define the same name, the nearer one wins and the other is recorded as *shadowed*. The agent definition narrows the set: `skills.from` limits the sources, `skills.include` names the skills to keep (`[]` means none), and `skills.exclude` drops names.

Each skill file is read once, without following a symlink, must resolve inside its source directory, and must be at most 256 KiB. A file that breaks any of these rules is skipped with a warning.

What reaches the prompt depends on `skills.load`:

- `index` (the default) puts one line per skill into the system prompt: the name, the file path, any `[tools: ...]` list, and the description. The prompt tells the model to call `read_file` on the path before using the skill. This is *progressive disclosure*: the full body costs tokens only when the model actually uses the skill.
- `full` puts every skill's complete body into the system prompt.

A rendered index looks like this (`format_skills_prompt` in `garuda/skills/loader.py`):

```text
## Available skills
- release-notes (/repo/.agent/skills/release-notes/SKILL.md) [tools: read_file, grep]: Draft release notes from merged PRs

To use a skill, read its file with read_file(<path>) first and follow its instructions. ...
```

A skill's `allowed-tools` is advice to the model, not enforcement. Skills are text and grant nothing. `garuda agent check <agent>` reports `skill.tool_not_granted` when a skill names a tool the agent does not have.

## Step 4: MCP servers

The Model Context Protocol (MCP) lets a separate process or web service offer tools to an agent. `garuda/mcp/config.py` and `garuda/mcp/client.py` handle it.

### Finding the configuration

With no explicit `--mcp-config`, `resolve_mcp_config_paths` looks for the first project file among `.agent/mcp.json`, `.agent/mcp.yaml`, `.garuda/mcp.json`, `.garuda/mcp.yaml` and `.cursor/mcp.json`, plus the user-level `mcp.json`. By default both are loaded and merged; a project entry wins on a name clash. Setting `GARUDA_MCP_MERGE=0` returns to "first file only".

Both the Cursor/Claude Desktop shape (`mcpServers` keyed by name) and a list shape are accepted. `${VAR}` placeholders are filled from the environment at load time.

### Trust for project servers

A server defined in the project's own config is repository content. Starting it would run a command the repository chose, so `partition_mcp_servers` splits the servers into trusted and untrusted before anything starts. An untrusted project server is skipped with a warning. If the agent definition names it in its MCP server list, or the entry is marked `required`, the run refuses instead.

`garuda mcp trust --workspace .` records a grant (`garuda/mcp/trust.py`). The grant binds the repository path, the server name, a digest of the entry as written (before `${VAR}` substitution, so no secret is hashed), and the launch files Garuda can identify, such as a local script. Changing any of these invalidates the grant.

Two keys carry authority and are read only from the user-level file: `tool_effects` (declaring a remote tool's effect) and `context_access` (allowing resource and prompt reads). In a project file they are ignored with a warning.

### Startup

```mermaid
sequenceDiagram
    participant M as McpClientManager
    participant A as server A (stdio)
    participant B as server B (http)
    M->>A: launch process, initialize, list_tools
    M->>B: connect, initialize, list_tools
    Note over M: barrier: wait up to 60 s for all
    A-->>M: ready
    B--xM: not ready in time, stopped
    Note over M: required and not ready? refuse the run
    M->>M: admit ready servers' tools in config order
```

`McpClientManager.start` launches every server at once, each owned by its own asyncio task. The `initialize` and `list_tools` handshakes each have a 10-second limit; HTTP and SSE connections have a 30-second connect limit. A server not ready within 60 seconds (`MCP_STARTUP_DEADLINE`) is stopped, so it can never add tools after the run's tool list is fixed. An optional server that fails is skipped; a `required` one stops every server and refuses the run before any prompt work.

Ready servers are admitted in configuration order. Each remote tool becomes an `McpRemoteTool` named `mcp__<server>__<tool>`, with characters outside `[a-zA-Z0-9_-]` replaced and the name cut to 64 characters. If two names collide after that, the later one gets a numeric suffix rather than silently shadowing the first.

### Calls, losses and reconnects

Each call has a 120-second limit. A timeout or server error becomes an error result for the model; it never crashes the turn. A call is sent at most once: if the server is not connected, the call fails instead of waiting for a reconnect.

### What a result may contain

`tool_call_result` in `garuda/mcp/content.py` turns the content blocks of one result into a `ToolResult`. Text stays text. An image does not go into the text as base64: it goes into `ToolResult.images`, the same path the `image_read` tool uses, and the loop shows it to a vision-capable model as an image. The text keeps a one-line placeholder for each image, so a model without vision still sees that one was returned. Only PNG, JPEG, GIF and WebP images are attached, at most 4 for one call, and all of one call's images together stay under `image_read`'s size limit. An image outside those limits leaves a line saying why it was not attached. Audio, binary resources and resource links leave a short line with their type, size or URI, and the text of an embedded text resource is kept up to 16 KiB. The how-to page has the user's view: [images and other content](../harness/mcp.md#images-and-other-content).

If a stdio server's process exits, the manager relaunches it at most three times per run, with backoff starting at 0.5 seconds and doubling up to 8 seconds. Before a relaunch it checks that the entry is unchanged and, for a project server, that the trust grant still holds. Tools the server starts listing after a reconnect are not exposed until a new run.

### Lazy discovery

Every tool schema in the prompt costs tokens on every request. When the MCP servers offer more than 10 tools (`DEFAULT_MCP_MAX_DIRECT_TOOLS`, overridable with `GARUDA_MCP_MAX_DIRECT_TOOLS`), `build_toolkit` does not list them. It adds two small tools from `garuda/tools/discovery.py` instead:

- `search_tool(query)` matches names and descriptions and returns a short summary of each match's arguments.
- `use_tool(name, arguments)` calls a discovered tool.

The tool runner resolves `use_tool` to the real target before screening, so the permission check and hooks see the actual tool name and arguments, not the wrapper.

### Resources and prompts

MCP servers can also offer resources and prompts. When your user-level config grants `context_access: [resources, prompts]` for a server, Garuda adds one read-only tool, `mcp__<server>__context`, with the actions `list_resources`, `read_resource`, `list_prompts` and `get_prompt`. Only identifiers the server listed may be read. Results are wrapped in an envelope marked `"trust": "untrusted_data"`, limited to 40 items per list and 16 KiB in total (`garuda/mcp/content.py`).

## Step 5: hooks and reminders around each call

Hooks are shell commands or Python callbacks that run around tool calls and session boundaries (`garuda/plugins/hooks.py`). They come from `settings.yaml`:

```yaml
hooks:
  before_tool:
    - match: "bash"
      command: "./check.sh"
  after_tool:
    - match: "*"
      command: "./log.sh"
```

The user-level settings file always loads. A project's `.agent/settings.yaml` hooks load only when your user-level settings set `trust_project_hooks: true`.

For one call, `ToolRunner.screen` in `garuda/core/tool_runner.py` works in this order:

```mermaid
flowchart TD
    A[model asks for a tool call] --> B[permission check]
    B -- denied --> X[error result to model]
    B -- allowed --> C[before_tool hooks]
    C -- blocked --> X
    C -- rewrote the call --> B2[permission check on the new call]
    B2 -- denied --> X
    B2 -- allowed --> D[execute tool]
    C -- unchanged --> D
    D --> E[shape or buffer large output]
    E --> F[after_tool hooks]
    F --> G[reminders observe the result]
```

A `before_tool` hook is a guard, so it fails closed. Exit code 0 allows the call, exit code 2 blocks it, and anything else (another exit code, a command that cannot start, a timeout) also blocks it. The hook receives the event as JSON on stdin, runs in its own process group, and has 30 seconds by default (`timeout:` up to 300). Only a hook in your user-level settings may set `on_failure: allow` to become advisory. `after_tool` and session hooks cannot block; their failures are logged.

*Reminders* (`garuda/plugins/reminders.py`) are declarative rules under `reminders:` in settings. A rule matches a tool name, an outcome (`success` or `error`) and up to eight argument conditions. When it matches, its text is queued and delivered as an advisory note at the start of the next turn. Each rule has its own cap (default 1, at most 8), the run has an overall cap (default 8), and each trigger is recorded as a `reminder` event in the session log. Project reminders need the same `trust_project_hooks` opt-in as project hooks.

## Why it works this way

- **Isolation between runs.** The layered registry exists because one process can host many runs. A custom tool registered for one run must not appear in another.
- **Cost.** Skill indexes and lazy MCP discovery both keep the prompt small. Full skill bodies and large MCP schemas are paid for only when used.
- **Trust boundaries.** A cloned repository is untrusted input. Everything that would execute repository-chosen code (project tool modules, project MCP servers, project hook commands) waits for a grant that only you can give, from a file the repository cannot write.
- **Bounded failure.** Every MCP step has a deadline, and a hung server becomes an error result. A slow or broken server cannot stall the agent.

## Next steps

<div class="grid cards" markdown>

-   :material-database-clock: **Next explainer: how sessions are recorded and resumed**

    ---

    What a run writes to disk, and how a later run continues from it.

    [:octicons-arrow-right-24: Read it](sessions.md)

-   :material-tools: **How-to: tools**

    ---

    The default tool set, the opt-in tools, and choosing tools per agent.

    [:octicons-arrow-right-24: Tools](../harness/tools.md)

-   :material-school: **How-to: skills**

    ---

    Write a `SKILL.md` and choose which skills an agent sees.

    [:octicons-arrow-right-24: Skills](../harness/skills.md)

-   :material-server-network: **How-to: MCP servers**

    ---

    Add a server, trust a project's servers, and read what failed at startup.

    [:octicons-arrow-right-24: MCP servers](../harness/mcp.md)

</div>

Also: [hooks](../harness/hooks.md), [Python tools](../harness/python-tools.md), [how a tool call gets screened](permissions.md) (what the permission check decides), [how the harness manages context](context.md) (what happens to large tool output), [how the native harness runs a task](native-harness-loop.md) (where tool calls sit in the turn loop).
