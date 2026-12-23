# Hooks and reminders

Run your own script before or after a tool call to block it or log it, and add short notes that reach the agent at the right moment.

**Hooks** are shell commands Garuda runs before or after a tool call, or when
a session starts or ends. **Reminders** are short advisory notes added to the
conversation after a matching tool result.

## Before you start

- Garuda installed, and a model the native harness can call
  ([Before you start](index.md#before-you-start)).
- Your global settings file, `~/.agent/settings.yaml`. Hooks and reminders
  there always load; a project's own load only when you
  [trust project hooks](#project-hooks).

## When to use it

- A rule is easier to write as a script than as a
  [permission pattern](permissions.md): a hook can block the call.
- You want your own log of every tool call, or a notification when a run ends.
  (To be told when a *flow* finishes, stops or waits, use the separate
  [`notify`](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits)
  setting.)
- You want to nudge the agent at the right moment ("after reading a YAML file,
  check which settings actually apply") without putting it in every prompt.

## Quick example

<div class="gd-steps" markdown>

1.  **Write the guard**

    Save this as `~/.agent/hooks/no-rm.sh` and make it executable
    (`chmod +x ~/.agent/hooks/no-rm.sh`):

    ```sh title="~/.agent/hooks/no-rm.sh"
    #!/bin/sh
    # Block any bash call that runs rm. Exit 2 blocks; exit 0 allows.
    if python3 -c 'import json,sys; sys.exit(0 if "rm " in json.load(sys.stdin)["arguments"].get("command", "") else 1)'; then
      echo "rm is not allowed here" >&2
      exit 2
    fi
    exit 0
    ```

2.  **Try it by hand**

    A hook reads one JSON event on stdin. Send it a sample before any agent
    depends on it:

    ```bash
    echo '{"event": "before_tool", "tool": "bash", "arguments": {"command": "rm -rf build"}, "session_id": "test"}' | ~/.agent/hooks/no-rm.sh; echo "exit code: $?"
    ```

    ```text title="What you should see"
    rm is not allowed here
    exit code: 2
    ```

3.  **Register it in your global settings**

    ```yaml title="~/.agent/settings.yaml"
    hooks:
      before_tool:
        - match: "bash"
          command: "~/.agent/hooks/no-rm.sh"
          timeout: 10
    ```

4.  **Run a task**

    ```bash
    garuda run -t "Clean the build directory and rebuild"
    ```

    A blocked call is logged as
    `Hook command '~/.agent/hooks/no-rm.sh' blocked tool bash (exit code 2)`,
    and the agent gets the refusal as the tool result.

</div>

## How to use it

### Hook events

```yaml title="~/.agent/settings.yaml"
hooks:
  before_tool:
    - match: "bash"            # tool-name glob, default "*"
      command: "./guard.sh"
      timeout: 10              # seconds, at most 300 (default 30)
  after_tool:
    - match: "*"
      command: "./log-call.sh"
  session_start:
    - command: "./notify-start.sh"
  session_end:
    - command: "./cleanup.sh"
```

| Event | Input on stdin (JSON) | Can block? |
|---|---|---|
| `before_tool` | `event`, `tool`, `arguments`, `session_id` | Yes |
| `after_tool` | `event`, `tool`, `arguments`, `result`, `is_error`, `session_id` | No |
| `session_start` | `event`, `task`, `session_id` | No |
| `session_end` | `event` and the run's result summary | No |

A `before_tool` hook is a guard and **fails closed**:

| Hook result | Effect |
|---|---|
| Exit 0 | The call runs |
| Exit 2 | The call is blocked |
| Any other exit, a command that can't start, a timeout | The call is blocked too, logged as `hook.failed_blocked` |

Each event's value is a **list** of entries, each starting with `- `. If a
settings file's `hooks` section or a `before_tool` entry has the wrong shape
(a guard written as a mapping instead of a one-item list, a bare string, a
non-string `command` or `match`, or an entry with no `command`), the run
refuses to start with an error naming the file and the entry, such as
`hooks.before_tool[0]`, rather than run without the guard. A malformed
`after_tool` or session entry is skipped with a warning naming it, and every
other hook still loads.

```yaml
# Wrong: refuses the run. Write `- match: bash` instead.
hooks:
  before_tool:
    match: bash
    command: ./guard.sh
```

Add `on_failure: allow` to a hook in your **global** file to make it advisory:
a failure then lets the call through. `after_tool` and session hooks cannot
block; their failures are logged and the run goes on.

Each hook runs in its own process group, which is killed on timeout, and never
past the run's deadline. A call made through MCP's `use_tool` gets the same
hooks as a direct call.

### Project hooks

Hooks in a project's `.agent/settings.yaml` run only if your global settings
say so, because a cloned repository must not run its own commands around
every tool call:

```yaml title="~/.agent/settings.yaml"
trust_project_hooks: true
```

Without it, project hooks are skipped with a warning. Project hooks always
fail closed; `on_failure: allow` is ignored there.

### Reminders

```yaml title="~/.agent/settings.yaml"
reminders:
  max_injections: 8            # shared cap per run (1-64, default 8)
  strict: false                # true: refuse to load on any invalid rule
  rules:
    - id: verify-effective-config
      text: "Before changing configuration, verify which settings actually apply."
      max_injections: 2
      when:
        tool: read_file
        outcome: success
        arguments:
          path: {glob: "*.yaml"}
```

```bash
garuda run --mode readonly -t "Read .agent/settings.yaml and explain the effective settings"
```

When a completed `read_file` of a YAML file matches, the next turn gets a note
labelled
`[reminder id=verify-effective-config source=".../settings.yaml" count=1; advisory]`.
It never interrupts a tool-result block or creates an extra turn.

| Rule field | Contract |
|---|---|
| `id` | 1–64 ASCII letters, digits, `_`, `.` or `-`; unique in its file |
| `text` | 1–2048 characters of advice, never executed |
| `max_injections` | 1–8 per run (default 1) |
| `when.tool` | Case-sensitive tool-name glob |
| `when.event` | `tool_result`; a rule needs `tool` or `event` |
| `when.outcome` | `success` or `error` |
| `when.arguments` | With `tool` only: up to 8 top-level argument names, each with exactly one `literal` or `glob` string; all must match the whole value |

- To remind after any failed tool call, use
  `when: {event: tool_result, outcome: error}`.
- Matching sees the final tool call and result after hooks. Denied and blocked
  calls produce no reminders.
- Identical triggers already delivered are not repeated for a rule; different
  ones can repeat up to the rule's limit and the run's shared cap. Counters
  survive compaction; a new run, including a resumed one, starts fresh.
- At most 32 rules load across all files. Invalid rules warn
  (`reminder.invalid`) and are skipped; with `strict: true` they refuse loading.
- A project may supply `rules` in `.agent/settings.yaml` only when your global
  settings set `trust_project_hooks: true`; otherwise they are reported as
  `reminder.untrusted` and ignored. A project cannot set `strict` or the shared
  cap.
- The session log records rule ids and counts, never the reminder text or
  tool arguments. The dashboard's run JSON shows them under
  `trajectory.reminders`.

## Examples

### Log every shell command the agent runs

Use this when you want your own record of what an agent ran, apart from the
session log. An `after_tool` hook cannot block anything, so a mistake in the
script never stops a run.

```sh title="~/.agent/hooks/log-bash.sh"
#!/bin/sh
# Append one line per finished bash call: session id, error flag, command.
python3 -c 'import json,sys; e=json.load(sys.stdin); print(e["session_id"], e["is_error"], e["arguments"].get("command", ""))' >> "$HOME/.agent/bash-calls.log"
```

```yaml title="~/.agent/settings.yaml"
hooks:
  after_tool:
    - match: "bash"
      command: "~/.agent/hooks/log-bash.sh"
```

Make the script executable with `chmod +x ~/.agent/hooks/log-bash.sh`. Each
`bash` call then adds one line to `~/.agent/bash-calls.log`.

### Remind the agent after any failed tool call

Use this when the agent tends to retry a failing command unchanged. The note
arrives on the turn after a tool error, at most twice in a run.

```yaml title="~/.agent/settings.yaml"
reminders:
  rules:
    - id: read-the-error
      text: "A tool call just failed. Read the error text before you retry, and change the call."
      max_injections: 2
      when:
        event: tool_result
        outcome: error
```

### A guard that warns but never blocks

Use this while you are still testing a new guard and do not want a bug in it
to block every `bash` call. With `on_failure: allow`, a crash or a timeout
lets the call through; an exit code of `2` still blocks.

```yaml title="~/.agent/settings.yaml"
hooks:
  before_tool:
    - match: "bash"
      command: "~/.agent/hooks/no-rm.sh"
      timeout: 10
      on_failure: allow
```

## In a workflow

Hooks and reminders apply only to the native harness, including native roles
in a flow. An external harness keeps its own hooks and settings and receives
neither. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "A guard that crashes blocks every call it matches"
    Test it by hand with a sample JSON event on stdin. A slow `before_tool`
    hook delays every matching call; keep `match` narrow.

!!! warning "`trust_project_hooks: true` is broad"
    It enables both shell hooks and reminder rules for every project you run
    in.

!!! note "Hooks are not part of an agent definition yet"
    `hooks.*` there is refused with `agent.unsupported_field`.

## Next steps

<div class="grid cards" markdown>

-   :material-shield-check: **Permissions**

    ---

    Allow, ask about or deny calls with patterns, no script needed.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-language-python: **Custom Python tools**

    ---

    Give the agent a new tool instead of guarding an existing one.

    [:octicons-arrow-right-24: Custom Python tools](python-tools.md)

-   :material-book-open-variant: **How a call is screened**

    ---

    Where hooks sit between the permission check and the tool.

    [:octicons-arrow-right-24: How a tool call gets screened](../how-it-works/permissions.md)

</div>

More: [Configuration reference](../reference/configuration.md#keys-that-belong-in-settingsyaml) ·
[CLI reference](../reference/cli.md#garuda-run) ·
Tutorials: [Block or log tool calls with a hook](../use-cases/customize.md#block-or-log-tool-calls-with-a-hook),
[Remind the agent after relevant tool calls](../use-cases/customize.md#remind-the-agent-after-relevant-tool-calls)
