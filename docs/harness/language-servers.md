# Language servers and diagnostics

Give the agent code navigation through a language server, and see what is checked after every edit.

With a language server configured, the agent gets an `lsp` tool for
definitions, references, hover, symbols and diagnostics, and an `lsp_apply`
tool for previewed semantic refactors. Without any setup, every native edit is
followed by a quick syntax check and, for Python, a lint.

## Before you start

- A working native harness: a provider key or a local model
  ([Before you start](index.md#before-you-start)).
- For the `lsp` tools: a language server installed on this machine, as a name
  on `PATH` or an absolute path (for example `pyright-langserver`). Post-edit
  diagnostics need no setup.

## When to use it

- Text search keeps finding the wrong thing: aliases, re-exports and inherited
  methods need the definition a language server resolves.
- You want a rename across files done by the language server, previewed first.

## Quick example

<div class="gd-steps" markdown>

1.  **Name the server in your global settings**

    ```yaml title="~/.agent/settings.yaml"
    language_servers:
      - name: pyright
        command: pyright-langserver
        args: ["--stdio"]
        extensions: [py, pyi]
    ```

2.  **Check what a run would use**

    This reads configuration only and starts nothing.

    ```bash
    garuda lsp list
    ```

3.  **Ask a question text search gets wrong**

    ```bash
    garuda run -t "Find every caller of load_profile, following re-exports"
    ```

</div>

## How to use it

### Configuration

| Key | Meaning |
|---|---|
| `name` | Required. A label |
| `command` | Required. A name on `PATH` or an absolute path |
| `args` | Arguments, such as `["--stdio"]` |
| `extensions` | Required. File extensions this server handles, such as `[py, pyi]` |
| `language_id` | LSP language id (default: the first extension) |
| `env` | Extra environment variables |
| `startup_timeout` | Seconds to start (default 20, at most 120) |
| `request_timeout` | Seconds per request (default 15, at most 120) |

A `language_servers` key in a project's `settings.yaml` is ignored and
reported (`agent.untrusted_project_language_server`): choosing an executable
is your decision, not the repository's. `garuda lsp list` shows each server,
where its command resolves, and any ignored project entries.

### The `lsp` tool

| Action | Returns |
|---|---|
| `definition`, `references`, `hover` | For a position in one file (1-based line and character column, as `read_file` shows) |
| `symbols` | The file's symbols |
| `diagnostics` | The server's diagnostics for the file |
| `status` | Each server's state, without starting it |
| `rename`, `code_action` | A preview of edits, with a `preview_token` |

- The server starts on the first request, in the workspace root, and stops
  with the run. A server that is missing, too slow to start, or exits is
  reported as failed and not restarted; when it exits, the status ends with
  the last of its stderr output. A malformed diagnostic, location or
  symbol in a server's reply is dropped; the rest are reported and the server
  keeps running.
- Diagnostics are tied to the file version Garuda last sent. Older ones are
  labelled stale, unversioned ones unknown, and no diagnostics are never
  reported as a clean file.
- Path rules screen the file you ask about and hide results in denied files;
  an "ask" path needs approval.

### Preview and apply a refactor

```bash
garuda run -t "Preview renaming helper to renamed across this workspace, inspect every replacement, then apply the preview and run the relevant tests"
```

The agent first calls `lsp` with, for example,
`{"action": "rename", "path": "main.py", "line": 1, "column": 14, "new_name": "renamed"}`.
The preview lists every file's edits, `document_version` and `sha256`; no file
is written. It then calls `lsp_apply` with the `preview_token`:

- Every target passes the normal write permission check.
- If any file changed since the preview, the whole edit is refused.
- A failed write restores every attempted file and reports `restored` or
  `rollback_failed`. This is compensating rollback, not a transaction.
- `lsp_apply` is offered only to agents whose tools can write files; a
  `preset: read-only` agent keeps `lsp` only.
- Previews are bounded (32 files, 256 edits), and only the four most recent are
  kept. File create, rename and delete operations and code actions with
  commands are refused.

### Post-edit diagnostics

After `write_file`, `edit` and `multi_edit`, the harness runs a syntax check on
the file and, for Python, a fast `ruff` lint, and reports problems in the tool
result. Clean edits stay quiet. On a problem, `edit` and `multi_edit` label each
diagnostic `introduced` (new) or `preexisting` when they can compare with the
file before the edit; otherwise `unknown`. A missing checker is reported as
`unavailable`, never as a pass.

```bash
garuda run --no-post-edit-lint -t "Reformat the config loader"
garuda run --no-post-edit-diagnostics -t "Generate the fixtures"
```

These checks are advice to the model, not verification. Use
[`--check`](budgets-and-checks.md#acceptance-checks) for a result you can rely
on.

## Examples

### Find every caller before you change a function

Use this before changing a function's signature, when a plain text search
would miss re-exports or find unrelated names. It is a read-only question, so
run it in read-only mode.

```bash
garuda run --mode readonly -t "Use the language server to list every caller of parse_date in src/, with file and line. Do not change anything"
```

### Add a second server for another language

Use this when a repository mixes languages. Each entry handles its own file
extensions; set `language_id` when the LSP language id differs from the
extension.

```yaml title="~/.agent/settings.yaml"
language_servers:
  - name: pyright
    command: pyright-langserver
    args: ["--stdio"]
    extensions: [py, pyi]
  - name: typescript
    command: typescript-language-server
    args: ["--stdio"]
    extensions: [ts]
    language_id: typescript
    startup_timeout: 60
```

```bash
garuda lsp list
```

## In a workflow

Language servers and post-edit diagnostics are native-harness features. A
native role uses them in a flow step; an external harness has its own
language integration. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "The server is not confined"
    The tool is labelled read-only because Garuda sends only read requests,
    but the server itself is not confined and may write caches or index files.
    Server requests to edit files are refused.

!!! note "Local workspaces only"
    Only local workspaces are served; Docker, remote, tmux and sandbox runs
    get an explicit refusal from `lsp`.

!!! note "Large refactors"
    Large refactors need several smaller previews.

## Next steps

<div class="grid cards" markdown>

-   :material-tools: **Built-in tools**

    ---

    See `grep`, `read_file` and the other tools `lsp` works beside.

    [:octicons-arrow-right-24: Built-in tools](tools.md)

-   :material-shield-check: **Permissions**

    ---

    Path rules screen what `lsp` reads and `lsp_apply` writes.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-check-decagram: **Acceptance checks**

    ---

    Have your own test command decide whether the work is verified.

    [:octicons-arrow-right-24: Budgets and acceptance checks](budgets-and-checks.md#acceptance-checks)

</div>

More: [CLI reference: `garuda lsp list`](../reference/cli.md#garuda-lsp-list) ·
[Configuration reference](../reference/configuration.md) ·
[Navigate code with a language server](../use-cases/customize.md#navigate-code-with-a-language-server) ·
[Preview and apply a semantic refactor](../use-cases/customize.md#preview-and-apply-a-semantic-refactor) ·
[Inspect post-edit diagnostics](../use-cases/change-code.md#inspect-post-edit-diagnostics)
