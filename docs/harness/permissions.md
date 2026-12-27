# Permissions

Decide which tool calls the agent may make freely, which need your approval, and which are always refused.

Before the harness runs any tool call, a permission engine screens it: the
tool name, the paths it names and, for shell tools, the command text. The
result is **allow**, **ask** (a person must approve) or **deny**. The
strictest answer wins.

## When to use it

- You want the agent to stop and ask before risky commands.
- Some files (`.env`, keys, `secrets/`) must never be read or written.
- You want certain safe commands to run without asking.

## Quick example

<div class="gd-steps" markdown>

1.  **Write the rules in an agent definition**

    ```yaml title=".agent/agents/careful.yaml"
    version: 1
    extends: garuda/build
    permissions:
      mode: smart
      rules:
        paths:
          deny: [".env", "**/*.pem", "secrets/**"]   # never read or write these
          ask: ["src/**"]                            # needs approval
        bash:
          allow_prefixes: ["git diff", "git status"] # skip the ask step
          deny: ['\bgit\s+push\b']                   # regex; deny always wins
    ```

2.  **Check the definition**

    ```bash
    garuda agent check careful
    ```

    A mistake in a rule is reported here, before anything runs.

3.  **Chat with that agent**

    ```bash
    garuda chat --agent careful --workspace .
    ```

    An edit under `src/` now shows an approval prompt, `.env` cannot be read,
    and `git push` is refused.

</div>

## How to use it

### How a call is screened

Every tool call goes through the same four stages. Pick a call and a
permission mode below to see the outcome.

--8<-- "docs/_snippets/tool-call-screening.md"

In plain words:

1. **The tool itself.** If a tool rule names the tool, that rule decides, in
   every mode. Otherwise `readonly` denies Garuda's write tools. A deny here
   ends the screening.
2. **The arguments.** A shell command goes through the command screen: your
   command rules and the built-in refusals and asks. Every path the call
   names goes through your path rules.
3. **Strictest wins.** Deny beats ask, and ask beats allow.
4. **The outcome.** An allowed call runs. An "ask" waits for a person; with
   nobody to answer, it is a denial. A denied call returns an error to the
   model, and the run continues.

The longer version, with the code paths, is in
[How a tool call gets screened](../how-it-works/permissions.md).

### Permission modes

| Mode | Behaviour |
|---|---|
| `smart` (default for `build`) | Applies tool, path and command rules; refuses dangerous commands and asks about risky ones |
| `readonly` | Allows inspection tools and side-effect-free shell commands; denies Garuda's write tools. Command (`bash`) rules are ignored |
| `auto` | Allows every request. Only tool rules apply; path rules, command rules and the built-in refusals are skipped (today the same as `yolo`) |
| `yolo` | Same as `auto`. Use only inside a boundary you trust independently, such as a Docker workspace |

Set the mode in an agent definition (`permissions.mode`) or for one run:

```bash
garuda run --permission-mode readonly -t "Summarize the open TODOs"
```

`--permission-mode` beats the agent's mode and `--mode`. `--mode readonly`
forces `readonly` over the agent's mode.

### Who answers "ask"

| Where the run is | What happens to an ask |
|---|---|
| `garuda chat` with a `smart` agent | You see `[garuda] Approve <action>? [y/N]` in the terminal |
| A dashboard conversation | An approval button in the browser |
| `garuda run`, `garuda run --bg`, a step of a flow started with `garuda flow run` or by a [trigger](../features/triggers.md) | Nobody is there, so it is denied at once |
| A step of a flow started from the dashboard, or a session of the [ACP server](../features/http-and-acp-server.md#acp-server) | It waits to be answered, and is then denied. A flow started in the foreground asks on the dashboard for 5 minutes. A run queued in the background, or an ACP server session, can also be answered with `garuda approvals answer`, for `approvals.park_timeout_sec` (300 seconds unless you set it) |

While a prompt waits, it can also be answered with `garuda approvals answer`
or the dashboard ([Sessions](sessions.md#answer-approvals-from-elsewhere)).

### Rules

Rules live under `permissions.rules` in a [version 1 agent
definition](agent-definitions.md). Older (legacy) profiles spell the same
blocks `tool_rules`, `path_rules` and `bash_rules` at the top level.

**Tool rules** map a tool name to `allow`, `ask` or `deny`. They apply in every
mode, including `auto` and `yolo`:

```yaml
permissions:
  rules:
    tools:
      bash: ask
      web_fetch: deny
      "browser:click": allow      # one action of the browser tool
```

**Path rules** are glob patterns under `deny` and `ask`. They screen the
`path` of file tools (`read_file`, `write_file`, `edit`, `multi_edit`, the
document and image readers), the path arguments of `grep`, `glob`, `ls` and
`lsp`, path-like words in shell commands, and a command's working directory.
So a `.env` deny rule covers `read_file(".env")`, `ls` or `grep` on it, and
`cat .env` alike.

- A relative pattern matches workspace contents. `**/build/**` refuses
  `build/key` but allows `src/a.py`, even when the workspace itself sits under
  a directory named `build`. An absolute pattern matches absolute paths.
- `./`, `..`, absolute paths and other spellings of a workspace path are
  normalized first.
- Patterns and paths are compared after Unicode NFC normalization and case
  folding, on every platform: `.env` and `.ENV`, or `secrets/key.pem` and
  `SECRETS/key.pem`, get the same decision. On a case-sensitive filesystem this
  deliberately over-denies distinct files.

**Command rules** screen `bash`, `bash_background` and `tmux_exec`:

| Key | Meaning |
|---|---|
| `deny` | Regular expressions; a match denies. Deny always wins |
| `allow_prefixes` | Literal prefixes (`git status`, `npm test`); a matching command skips the ask step, but only when what follows is plain arguments, with no `;`, `&`, `|`, `<`, `>`, `$(…)` or backticks |
| `ask` | Regular expressions; a match asks |

Commands are checked in this order: your `deny` and the built-in refusals,
then `allow_prefixes`, then your `ask` and the built-in asks, then allow.

### Built-in command screening (`smart`)

- **Refused:** recursive force-removal of `/`, `~`, `$HOME` and similar
  root or home targets (in any flag spelling), `mkfs` in any spelling
  (`mkfs -t ext4`, `mkfs.<type>`, `/sbin/mkfs`) and `mke2fs`, `dd` writing to
  a `/dev/` device, and the classic fork bomb. The format check matches the
  name as a whole word wherever it appears (and `mkfs.` anywhere), so a mention
  such as `man mkfs` is refused too.
- **Asked:** any recursive `rm`, `dd` reading a `/dev/` device, `mkswap`,
  `wipefs`, `sudo`,
  `chmod`, `chown`, and running a `curl` or `wget` download with a shell or
  Python, whether piped in (also by path or behind `sudo`, `env`, `command`,
  `exec` or `nohup`) or fed through `<(…)`, `$(…)` or backticks.
- Both the command as written and its joined line continuations are checked.
  A command that cannot be fully parsed asks rather than allows.

### Read-only screening

In `readonly`, Garuda's write tools are denied (`write_file`, `edit`,
`multi_edit`, `lsp_apply`, `code_cell`, `python_codemod`, `tmux_exec`,
`bash_background`, `kill_task`, the debugger tools). A shell command runs only
if it is a recognised inspection command with no redirect, backgrounding,
substitution or `sudo`; interpreters, build tools, test runners, `find` and
`git` are refused. Arguments and environment overrides are checked too:
output-file options, program-execution options and loader or search-path
overrides are refused.

### Read-only gaps

Native read-only is a guardrail with known gaps:

- **MCP tools** are not treated as writes, so a write-capable MCP tool still
  runs. Pass an empty `--mcp-config` when nothing may change.
- **Environment variables:** `env` and `printenv` count as inspection, so
  variables, including API keys, can reach the model.
- **Broad reads:** path rules see only literal arguments, including a path
  attached to an option or key (`--file=PATH`, `-aPATH`, `if=PATH`). `grep -r pattern .`
  or a shell wildcard can return content from a denied path that was never
  named.

For a hard guarantee use a Docker workspace, a read-only mount or a copy of
the project, and add [`--no-edits`](workspaces.md#check-that-a-run-changed-nothing)
so Garuda checks the workspace afterwards.

### Project agents and the ceiling

An agent defined inside the repository cannot set a permission mode above
your ceiling, `smart` unless you raise it (`agent.project_widening`):

```yaml title="~/.agent/settings.yaml"
agents:
  project_ceiling: smart   # readonly | smart | auto | yolo
```

An explicit `--permission-mode` is your own choice and is used as given.

### Subagents

A [subagent](subagents.md) can never do more than the run that started it.
Each of its calls must pass both its own rules and its parent's effective
permissions; the stricter decision wins, and an approval is asked once,
through the parent.

## Examples

### Keep secrets out of reach

Use this in any project that has credentials on disk. A path deny rule
covers the file tools, `grep`, `ls` and a shell command that names the file.

```yaml title=".agent/agents/no-secrets.yaml"
version: 1
extends: garuda/build
permissions:
  rules:
    paths:
      deny: [".env", "**/*.pem", "secrets/**"]
```

```bash
garuda run --agent no-secrets -t "Add a /health endpoint to src/api/app.py and a test for it"
```

### A headless run that can never push or touch migrations

Use this for `garuda run` in a script. Nobody can answer an "ask" there, so
use `deny` for what must never happen, and keep the files the task has to
edit out of `ask`.

```yaml title=".agent/agents/ci-fixer.yaml"
version: 1
extends: garuda/build
permissions:
  mode: smart
  rules:
    paths:
      deny: [".env", "migrations/**"]
    bash:
      deny: ['\bgit\s+push\b']
```

```bash
garuda agent check ci-fixer
garuda run --agent ci-fixer -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
```

### Look, don't touch

Use the `readonly` mode for one run when you only want answers.

```bash
garuda run --permission-mode readonly -t "Summarize the open TODOs"
```

## In a workflow

A native role's `permissions` key sets the permission mode, and a
`--permission-mode` you pass can only lower it. Unattended flow steps deny
every ask. An external harness (Claude Code, Codex) uses its own permission
modes, which Garuda maps from the role's `permissions`; these rules do not
apply inside it. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "Rules are not a sandbox"
    Permission rules screen what the agent **asks** to do. Shell indirection
    and broad commands can reach paths that were never named. Use a
    [Docker workspace](workspaces.md#docker) for untrusted code.

!!! warning "`auto` and `yolo` skip path and command rules"
    In `auto` and `yolo`, path rules, command rules and the built-in
    refusals are skipped entirely; only tool rules remain. Use them only
    inside a boundary you trust independently.

!!! note "Other limits"
    - In `garuda run`, an "ask" is a denial. A rule set that asks for
      everything makes a headless run unable to work.
    - A malformed argument (a non-string `command`, `cwd` or file `path`, or
      a NUL byte in one) is refused as a tool error in every mode, including
      `yolo`.
    - A misspelled browser action in a tool rule (`browser:clik`) refuses the
      definition.

## Next steps

<div class="grid cards" markdown>

-   :material-cube-outline: **Workspaces and sandboxes**

    ---

    Add a real boundary: run commands in Docker or the OS sandbox.

    [:octicons-arrow-right-24: Workspaces and sandboxes](workspaces.md)

-   :material-tune: **Modes**

    ---

    Read-only, plan and build, and how `--mode` sets permissions.

    [:octicons-arrow-right-24: Modes](modes.md)

-   :material-robot: **Agent definitions**

    ---

    Where permission rules live, next to tools and limits.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md)

-   :material-hook: **Hooks and reminders**

    ---

    Write a rule as a script when a pattern is not enough.

    [:octicons-arrow-right-24: Hooks and reminders](hooks.md)

</div>

More: How it works: [How a tool call gets screened](../how-it-works/permissions.md) ·
[CLI reference: `garuda run`](../reference/cli.md#garuda-run) ·
[Configuration reference](../reference/configuration.md) ·
Tutorial: [Create your own agent](../use-cases/customize.md#create-your-own-agent) ·
[Browser tool](browser.md#permissions)
