# Run and chat

Run one task headless with `garuda run`, or work interactively with `garuda chat`.
Both start the native harness: a model, its tools and your permissions, in a
workspace directory. Both save the work as a [session](sessions.md).

## When to use it

- `garuda run` for a task you can state up front: from a terminal, a script
  or CI. Nobody is asked anything during the run, so an action that needs
  approval is denied.
- `garuda chat` when you want to steer turn by turn and approve risky actions
  yourself.

## Quick example

```bash
garuda run -t "Add a docstring to every public function in src/calc/__init__.py"
garuda chat --workspace .
```

## How to use it

### `garuda run`

Give the task with `-t` or read it from a file with `-f`:

```bash
garuda run -t "Fix the flaky test in tests/test_cache.py"
garuda run -f task.md --workspace /path/to/project
```

Without `--role` or `--runtime`, `garuda run` uses the native harness (unless
a routing rule in your global settings picks another runtime; pass
`--runtime native` to pin it). The most used options:

| Option | What it does | Page |
|---|---|---|
| `--workspace DIR` | Directory the agent works in (default: current directory) | [Workspaces](workspaces.md) |
| `--model MODEL` | Model for this run, `provider/model` | [Models](models.md) |
| `--agent NAME`, `--agent-file PATH` | Agent definition to run (default `build`) | [Agent definitions](agent-definitions.md) |
| `--mode MODE` | `interactive` (default), `readonly`, `eval`, `rigorous` | [Modes](modes.md) |
| `--permission-mode MODE` | `smart`, `readonly`, `auto`, `yolo` | [Permissions](permissions.md) |
| `--no-edits` | Read-only, and check afterwards that nothing changed | [Workspaces](workspaces.md#check-that-a-run-changed-nothing) |
| `--workspace-kind KIND` | `local`, `sandbox`, `tmux`, `docker`, `remote`, `container` | [Workspaces](workspaces.md) |
| `--isolation MODE` | `shared`, `worktree`, `auto` | [Workspaces](workspaces.md#git-worktrees) |
| `--max-turns`, `--deadline-sec`, `--max-run-tokens`, `--max-run-cost-usd` | Budgets | [Budgets and checks](budgets-and-checks.md) |
| `--check COMMAND` | Your acceptance check, run after the session | [Budgets and checks](budgets-and-checks.md#acceptance-checks) |
| `--name`, `--resume`, `--fork`, `--with`, `--bg` | Name, continue, branch, reuse and background sessions | [Sessions](sessions.md) |
| `--mcp-config FILE` | MCP servers for this run | [MCP servers](mcp.md) |
| `--load-project-tools` | Import `.agent/tools/*.py` | [Custom Python tools](python-tools.md) |

Output options:

| Option | What it does |
|---|---|
| (none) | On a terminal, assistant text streams live; the final answer prints at the end |
| `--no-stream` | No live previews; print ordinary output only |
| `--quiet` | Print only the final message, without startup notices or live output |
| `--json` | Print every event as one JSON object per line on stdout |
| `--trajectory FILE` | Also save the run's events to a JSONL file |

```bash
garuda run --json -t "Explain how the request router works" > events.jsonl
garuda run --quiet -t "Explain how the request router works"
```

Other switches, mostly for experiments: `--persistent-shell` keeps one shell
alive across `bash` calls so `cd`, environment and virtualenv persist (local
workspace); `--no-bootstrap` skips the environment probe at session start;
`--no-post-edit-diagnostics` and `--no-post-edit-lint` turn off the checks after
edits ([Language servers and diagnostics](language-servers.md#post-edit-diagnostics));
`--no-verifier` accepts the first final answer without the completion gate;
`--no-three-step-summary` turns off the three-step summarizer used when context
is compacted.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | The run completed |
| `1` | The run ran and failed |
| `2` | Refused before any work started (`Error: CODE: message` on stderr) |
| `3` | A `--no-edits` run changed the workspace; its output is withheld |
| `130`, `143` | Interrupted (Ctrl-C or SIGTERM); the session is saved as `cancelled` |

Exit code `0` means the agent's completion was accepted, not that your tests
pass. Add `--check` for that.

### `garuda chat`

```bash
garuda chat --workspace .
garuda chat --agent plan --workspace .
garuda chat --mode readonly --workspace .
```

- Type a task at the `task>` prompt. The agent works, then waits for the next
  one, keeping the conversation.
- When the agent wants an action its rules mark "ask", you see
  `[garuda] Approve <action>? [y/N]`. Anything but `y` or `yes` denies it.
  The prompt appears when the agent's own permission mode is `smart`, as with
  the default `build` agent; with other agents asks are denied.
- While a prompt waits you can also answer it from another terminal or the
  dashboard ([Sessions](sessions.md#answer-approvals-from-elsewhere)).
- `@name` in a message attaches the brief of an earlier session named `name`.
- Press ++enter++ on an empty line, or ++ctrl+d++, to finish.
- Press ++ctrl+c++ while the agent is working to cancel that turn. The chat
  prints `Bye.` and ends with exit code `130`; the session is saved as
  `cancelled`, keeping the earlier turns and the usage already reported.

`garuda chat` takes the model, agent, mode, permission, MCP and `--with`
options of `garuda run`, and the workspace kinds `local`, `sandbox`, `tmux`,
`docker` and `remote`. It has no budget, `--check`, `--bg` or resume options.

## In a workflow

A `garuda.yaml` role with `harness: native` runs a step on this harness, as
`garuda run --role NAME` would; nobody answers approvals in an unattended
step. See [Workflows](../workflows/index.md) and
[Harness and workflows together](../guides/harness-and-workflows.md).

## Limits and gotchas

- A headless run (`garuda run`, `--bg`, a flow step) has nobody to approve
  anything, so every "ask" becomes a denial. Write rules that allow what the
  task needs, or use `garuda chat`.
- `garuda run` needs a provider key or a configured local model. Without one
  the first model call fails.
- `--max-turns`, `--max-run-tokens`, `--max-run-cost-usd` and `--mcp-config`
  are native-only; `garuda run` refuses them on an external runtime.
- Closing the terminal under a running `garuda chat` may leave its workspace
  lease held; see [Workspaces](workspaces.md#when-a-run-dies).

## See also

- How it works: [How the native harness runs a task](../how-it-works/native-harness-loop.md).
- [CLI reference: `garuda run` and `garuda chat`](../reference/cli.md#garuda-run)
- [Configuration reference](../reference/configuration.md)
- Tutorials: [Explore safely](../use-cases/explore.md),
  [Change code](../use-cases/change-code.md#chat-and-approve-risky-actions-yourself)
- [Sessions](sessions.md), [Permissions](permissions.md), [Modes](modes.md)
