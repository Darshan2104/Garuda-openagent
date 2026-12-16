# MCP servers

Add tools, resources and prompts from MCP servers. A
[Model Context Protocol](https://modelcontextprotocol.io) server offers tools
from another system: an issue tracker, documentation search, a database. The
harness starts the servers you configure and gives their tools to the agent as
`mcp__<server>__<tool>`.

## When to use it

The agent needs a capability no built-in tool has, and an MCP server already
provides it.

## Quick example

Create `.agent/mcp.json` in the project (or `~/.agent/mcp.json` for all
projects):

```json
{
  "mcpServers": {
    "docs-files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "./docs"]
    },
    "issues": {
      "url": "https://mcp.example.com/mcp"
    }
  }
}
```

Check it, trust the project's servers, then connect and list their tools:

```bash
garuda mcp list --no-connect
garuda mcp trust
garuda mcp list
garuda run -t "List the open issues labelled bug"
```

## How to use it

### Where configuration comes from

| File | Trust |
|---|---|
| `~/.agent/mcp.json` | Yours; always used |
| `--mcp-config FILE` | Yours; used for this run instead of discovery |
| `.agent/mcp.json` or `.agent/mcp.yaml` (also `.garuda/`) | Project; each server needs `garuda mcp trust` |
| `.cursor/mcp.json` | Project; each server needs `garuda mcp trust` |

Project and global servers are merged; a trusted project entry wins a name
clash. Set `GARUDA_MCP_MERGE=0` to turn merging off. An agent definition can
name which servers start with `tools.mcp: [docs-files]` and a config file with
`tools.mcp_config`.

### Server entries

| Key | Meaning |
|---|---|
| `command`, `args`, `env` | A local server started over stdio, in the workspace root. `command` may be a list such as `["npx", "-y", "pkg"]`: the first item is the command and the rest go before `args` |
| `url` | A remote server over HTTP (`transport: sse` for an SSE server) |
| `headers` | HTTP headers; `auth` (or `token`, `bearer`) is shorthand for a bearer `Authorization` header, used only when no `Authorization` header is given in any letter case |
| `required` | `true`: the run refuses unless this server is ready |
| `tool_effects` | Global file only: declare a tool read-only for collection workers |
| `context_access` | Global file only: `["resources", "prompts"]` exposes the server's resources and prompts |

`${VAR}` in `command`, `args`, `env` and `url` is replaced from the
environment, so keep tokens out of the file. An undefined variable becomes an
empty string, with a warning.

### Trust a project's servers

A server defined by the project's own config does not start, and its URL is not
contacted, until you trust it:

```bash
garuda mcp trust
garuda mcp trust issues --yes
```

`garuda mcp trust` shows what each server would run and records your answer
for that exact entry in this repository. It asks at a terminal; in a script,
review the servers yourself and pass `--yes`. Editing the entry, or a launch
file it uses (a script, a local module or package tree, a `--require` file),
means trusting it again. Code-loading environment variables (`NODE_OPTIONS`,
`PYTHONPATH`, `LD_PRELOAD` and similar), package runners such as `npx`, and
paths Garuda cannot resolve are shown as **code not pinned** before you agree:
the grant then covers the configuration only, not what gets downloaded or
imported. Until trusted, runs skip the server with
`agent.untrusted_project_code`.

### Startup and failures

- Servers start together behind one 60-second barrier. A `required` server
  that is not ready by then refuses the run before the agent is prompted.
  An optional server (the default) that fails is skipped and shown as
  `failed` with its reason:

```text
Server status:
  - docs-files [optional] ready (14 tool(s))
  - issues [required] failed: ConnectError: ... (0 tool(s))
Error: required MCP server(s) not ready: issues (failed: ...). Fix the server, or mark it `required: false` to let runs continue without it.
```

- A config file that does not parse (one trailing comma is enough), or that is
  missing or not UTF-8, refuses the run, and `garuda mcp list` and
  `garuda mcp trust` exit 2 with `mcp.config_invalid`, rather than loading no
  servers. An empty file means no servers.
- A server name must be a string: quote YAML keys such as `"on":` or `"123":`,
  which YAML otherwise reads as a boolean or a number. A `null` value in `env`
  or `headers` is ignored with a warning. A malformed entry is skipped with a
  warning, or refuses the run when it is `required`.
- A local server whose process exits is relaunched up to 3 times per run, with
  backoff. A call in flight when it exited fails and is never replayed. Remote
  servers are not reconnected.
- Each run records the servers' states as `mcp_servers` in the session's
  `meta.json`.

### Many tools

Above 10 MCP tools (`GARUDA_MCP_MAX_DIRECT_TOOLS` changes this), the agent gets
two meta-tools instead of every schema: `search_tool` to find a tool and
`use_tool` to call it. This keeps the prompt small. A tool called through
`use_tool` gets the same permission checks and hooks as a direct call.

### Images and other content

A tool's text output reaches the agent as text. An image the tool returns (a
screenshot from a computer-use server, for example) is shown to a
vision-capable model as an image, the same way `image_read` shows one, and the
tool result says where it was, such as `[image 1: image/png, 85 KB, attached for
you to view]`. A model without vision sees only that line. Base64 data never
goes into the text.

- Only PNG, JPEG, GIF and WebP images are attached, at most 4 per call, and all
  of one call's images together stay under `image_read`'s size limit (8,000,000
  base64 characters). An image outside these limits leaves a line saying why it
  was not attached.
- Audio, binary resources and resource links leave a short line with their type,
  size or URI. The text of an embedded text resource is kept, up to 16 KB.

### Resources and prompts

Resource and prompt access is off by default. Turn it on for one server in the
**global** `~/.agent/mcp.json`:

```json
{
  "mcpServers": {
    "docs": {
      "command": "docs-mcp",
      "context_access": ["resources", "prompts"]
    }
  }
}
```

The agent then has `mcp__docs__context`, with actions `list_resources`,
`read_resource`, `list_prompts` and `get_prompt`. Results are labelled
untrusted data and never enter the system prompt. Listings cover the first 40
entries; resource templates, further pages and subscriptions are not
supported. A project entry cannot grant this access.

## In a workflow

MCP servers configured here belong to the native harness. An external harness
keeps its own MCP configuration, and Garuda does not forward these servers to
it; `--mcp-config` is refused on an external runtime. See
[Workflows](../workflows/index.md).

## Limits and gotchas

- MCP servers run on the host, even with a Docker workspace.
- MCP tools are not held to read-only: a write-capable MCP tool still runs in
  `--mode readonly`. For an untrusted repository, or when nothing may change,
  pass an empty config: `echo '{}' > ~/empty-mcp.json`, then
  `--mcp-config ~/empty-mcp.json`.
- Trust selects a configuration; it does not prove what the server does.
- Collection workers treat MCP tools as effect-unknown and cannot use them,
  unless your global file declares one with `"tool_effects": {"tool": "read_only"}`.

## See also

- How it works: [How tools, skills and MCP servers are loaded](../how-it-works/tools-skills-mcp.md).
- [CLI reference: `garuda mcp list`](../reference/cli.md#garuda-mcp-list),
  [`garuda mcp trust`](../reference/cli.md#garuda-mcp-trust)
- Tutorials: [Connect MCP tools](../use-cases/customize.md#connect-mcp-tools),
  [Read MCP resources and prompts](../use-cases/customize.md#read-mcp-resources-and-prompts)
- [Built-in tools](tools.md), [Permissions](permissions.md),
  [Configuration reference](../reference/configuration.md)
