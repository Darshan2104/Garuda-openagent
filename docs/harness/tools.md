# Built-in tools

See every tool the harness can give a model, and choose which ones a run gets.

The tools cover files, edits, shell, search, web, documents and more. An agent
definition chooses which ones a run gets; MCP servers and your own Python
tools are added on top.

## When to use it

- You want to know what the agent can do in a run.
- You want an agent with fewer tools (a reader that cannot edit) or with an
  opt-in tool (the browser, a debugger, a Python cell).

## Quick example

A docs-only agent: it can read, search and edit files, and has no shell.

```yaml title=".agent/agents/docs-writer.yaml"
version: 1
extends: garuda/build
tools:
  preset: none
  add: [read_file, write_file, edit, grep, glob, ls, task_complete]
```

```bash
garuda agent show docs-writer
garuda run --agent docs-writer -t "Fix the broken links in docs/"
```

`garuda agent show` prints the final tool list, so you can check it before the
run.

## How to use it

### The default set

The default `build` agent gets these tools:

| Group | Tools | What they do |
|---|---|---|
| Shell | `bash` | Run a command in the workspace |
| | `bash_background`, `task_output`, `kill_task` | Start a long command (server, watcher, slow build), read its output (`wait_seconds` blocks until it exits or prints a pattern), stop it |
| | `tmux_exec`, `tmux_capture` | Run a command in, or read, a persistent tmux pane; work only in a `tmux` workspace |
| Files | `read_file` | Read a file, a line range, or (Python) an outline of its definitions with `outline: true` |
| | `write_file` | Create a file or rewrite a small one |
| | `edit`, `multi_edit` | Exact string replacement; `multi_edit` applies several to one file, all or nothing |
| Search | `grep`, `glob`, `ls` | Paged content search (`next_cursor`, `per_file_limit`), file patterns, directory listing |
| Planning | `todo`, `update_goal` | A step list, and a goal that survives context compaction |
| | `contract` | Resolve acceptance criteria (used in `--mode eval`) |
| Web | `web_fetch` | Fetch a public URL as text with a source block (URL, time, status, digest, completeness) |
| | `web_search` | Search the web: SerpAPI when `SERPAPI_API_KEY` is set, otherwise DuckDuckGo |
| Documents | `read_pdf`, `read_spreadsheet` | Read PDFs and spreadsheets (needs `pip install -e ".[docs]"`) |
| | `image_read` | Show an image to a vision-capable model |
| Large output | `buffer_grep`, `buffer_slice`, `buffer_list`, `buffer_query` | Read back tool output that was too large to show ([Context](context.md#large-tool-output)) |
| Delegation | `invoke_subagent` | Start a child agent ([Subagents](subagents.md)) |
| Finish | `task_complete` | End the task with a summary |

The `plan`, `explore` and `reviewer` agents get a read-only subset
([Modes](modes.md#the-packaged-agents)).

### Tools added when you turn a feature on

| Tool | Added when | Page |
|---|---|---|
| `lsp`, `lsp_apply` | A language server is configured in your global settings | [Language servers](language-servers.md) |
| `remember` | The agent sets `memory.notes: propose` | [Memory notes](memory.md) |
| `delegate_collection` | A collection model is bound and collection is enabled | [Subagents](subagents.md#a-cheaper-model-for-investigation) |
| `browser` | Your global settings configure a bridge **and** the agent's tools name `browser` | [Browser tool](browser.md) |
| `search_tool`, `use_tool` | MCP servers expose more tools than the direct threshold | [MCP servers](mcp.md) |
| `mcp__<server>__<tool>` | MCP servers are configured | [MCP servers](mcp.md) |
| Your tools | `--load-project-tools`, or registered from Python | [Custom Python tools](python-tools.md) |

### Opt-in tools

These are not in the `build` agent's list; name them in `tools.add`.
`code_cell` and the debugger tools are also left out of `preset: all`.

| Tool | What it does | Needs |
|---|---|---|
| `code_cell` | Run a short Python cell in a confined scratch process, with no workspace mount or network; it can call other tools through `tool(name, arguments)` | Docker, remote Docker or the Linux sandbox; not in read-only mode |
| `debug_launch`, `debug_inspect`, `debug_variables`, `debug_control` | Launch a workspace Python file under `debugpy`, set breakpoints, inspect frames and variables, step | `debugpy` installed; local workspace |
| `python_codemod` | Preview, then apply, a bounded `rename_import` across listed Python files | Python sources |

```yaml title=".agent/agents/with-cell.yaml"
version: 1
extends: garuda/build
tools:
  add: [code_cell]
  options:
    code_cell: {timeout: 10, output_bytes: 32768, nested_calls: 8}
```

Worked examples: [confined Python cell](../use-cases/advanced.md#aggregate-tool-results-in-a-confined-python-cell),
[debugger](../use-cases/advanced.md#debug-an-agent-launched-python-script),
[import migration](../use-cases/change-code.md#preview-a-python-import-migration),
[versioned edits](../use-cases/change-code.md#refuse-edits-to-files-that-changed-since-they-were-read).

### Choosing tools in an agent definition

| Key | Meaning |
|---|---|
| `tools.preset` | `all` (every built-in except opt-in tools), `read-only` (built-ins whose effect only reads, plus `task_complete`), `none`, or `inherit` from the parent |
| `tools.add`, `tools.remove` | Edit the list after the preset |
| `tools.options` | Per-tool settings, below |
| `tools.subagents` | Agents `invoke_subagent` may start |
| `tools.mcp`, `tools.mcp_config` | Which MCP servers start, from which config |
| `tools.tmux`, `tools.marker_polling` | tmux tool behaviour |

Per-tool options:

| Tool | Options |
|---|---|
| `bash` | `timeout_sec`, `max_output_bytes` |
| `web_fetch`, `web_search` | `allowed_domains`: a host and its subdomains, redirects included |
| `edit`, `multi_edit` | `contract: legacy` (default) or `versioned` |
| `code_cell` | `timeout`, `output_bytes`, `nested_calls` |
| `debug_launch` | `max_variables`, `max_depth`, `max_chars`, `output_chars` |

```yaml
tools:
  options:
    bash: {timeout_sec: 120, max_output_bytes: 65536}
    web_fetch: {allowed_domains: [docs.python.org]}
```

An unknown tool name or option refuses the definition before the run starts.
`garuda agent show NAME` prints the final tool list.

### Behaviours worth knowing

- **Parallel calls.** Several calls in one model response run in the same
  turn: read-only tools in parallel, the rest in order.
- **Web safety.** `web_fetch` reaches public addresses only: private,
  loopback and shared (`100.64.0.0/10`) addresses are refused, on the first
  request and every redirect. Page text arrives labelled as data, not
  instructions. `allowed_domains` limits what the tool requests; it is not
  network confinement.
- **Persistent shell.** `garuda run --persistent-shell` keeps one shell across
  `bash` calls (local workspace), so `cd`, environment and an activated
  virtualenv persist.
- **Commands get no input.** A `bash` command in a local or sandbox
  workspace, and each command in the persistent shell, runs with standard
  input at `/dev/null`. A command that reads input (`cat`, `tee`, `read`)
  sees end of input at once and returns its own exit status. It never reads
  Garuda's input or your terminal, and it does not wait for its timeout.
- **A process left running with `&`.** In a local workspace, a `bash` call
  returns when its shell exits. If the command left a process holding its
  output open (`server &` without a redirect), the call waits at most 5
  seconds more, keeps the output already read, and leaves the process
  running. Only a real timeout stops the command and its children. For a
  server or watcher, prefer `bash_background`.
- **Timeouts keep output.** A `bash` command runs for at most 120 seconds
  unless the call or `tools.options.bash.timeout_sec` says otherwise. A
  command that times out keeps the output it had printed and gets a
  `Command timed out after Ns` note, in local, Docker, remote and
  existing-container workspaces alike.
- **Edits keep line endings.** `edit` and `multi_edit` leave line endings
  outside the replacement as they were, including mixed ones. When
  `old_string` matches only after ignoring indentation, the new lines take the
  line ending of the lines they replace.
- **Post-edit checks.** After `write_file`, `edit` and `multi_edit`, a syntax
  check and a fast Python lint run
  ([Diagnostics](language-servers.md#post-edit-diagnostics)).

## Examples

### A reviewer that can read but not write

Use this when an agent should inspect code and report, and must not have a
writing tool at all. `read-only` keeps the built-in tools whose effect only
reads, plus `task_complete`.

```yaml title=".agent/agents/reader.yaml"
version: 1
extends: garuda/build
tools:
  preset: read-only
permissions:
  mode: readonly
```

```bash
garuda agent check reader
garuda run --agent reader -t "List the public functions in src/api/ that have no tests"
```

### Limit the web and cap the shell

Use this when the agent may look things up, but only in the documentation you
name, and no command should run longer than two minutes.

```yaml title=".agent/agents/bounded.yaml"
version: 1
extends: garuda/build
tools:
  remove: [web_search]
  options:
    bash: {timeout_sec: 120, max_output_bytes: 65536}
    web_fetch: {allowed_domains: [docs.python.org]}
```

```bash
garuda run --agent bounded -t "Replace the deprecated datetime.utcnow() calls, following the Python docs"
```

## In a workflow

These tools exist only in the native harness. When a native role runs a flow
step, its agent's tools apply as above. An external harness (Claude Code,
Codex) uses its own tools; Garuda cannot add or remove them. See
[Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "Tool lists are not a sandbox"
    `allowed_domains` limits what the web tools request; it does not confine
    the network. In a local workspace, a shell command can still reach
    anything your user can, unless a permission rule refuses it. Use
    [permission rules](permissions.md) and a
    [Docker workspace](workspaces.md#docker) when that matters.

!!! note "Tools that need something else"
    - Read-only permissions deny every writing tool even if the agent lists it.
    - `tmux_exec` and `tmux_capture` fail outside a `tmux` workspace.
    - `read_pdf` and `read_spreadsheet` need the `docs` extra installed.
    - `image_read` needs a vision-capable model.

## Next steps

<div class="grid cards" markdown>

-   :material-robot: **Agent definitions**

    ---

    Put a tool list, permissions and limits in one file.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md#tools)

-   :material-shield-check: **Permissions**

    ---

    Decide which tool calls run, ask or are refused.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-server-network: **MCP servers**

    ---

    Add tools from another system.

    [:octicons-arrow-right-24: MCP servers](mcp.md)

-   :material-language-python: **Custom Python tools**

    ---

    Write a tool of your own in a few lines.

    [:octicons-arrow-right-24: Custom Python tools](python-tools.md)

</div>

More: [How tools, skills and MCP servers are loaded](../how-it-works/tools-skills-mcp.md) ·
[Configuration reference](../reference/configuration.md) ·
[CLI reference](../reference/cli.md#garuda-run) ·
[Explore safely](../use-cases/explore.md) ·
[Teach it your project](../use-cases/customize.md)
