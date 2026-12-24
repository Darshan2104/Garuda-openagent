# Run and chat

Run one task headless with `garuda run`, or work turn by turn with `garuda chat`.

Both commands start the native harness: a model, its tools and your
permissions, in a workspace directory. Both save the work as a
[session](sessions.md).

## Before you start

- Garuda installed, and a provider API key or a local model server
  ([what the native harness needs](index.md#before-you-start)).
- A project directory to work in. A clean Git tree makes the result easy to
  review with `git diff`.

## When to use it

| Command | Use it when | Approvals |
|---|---|---|
| `garuda run` | You can state the task up front: from a terminal, a script or CI | Nobody is asked anything during the run, so an action that needs approval is denied |
| `garuda chat` | You want to steer turn by turn | You approve risky actions yourself |

## Quick example

=== "One task (`garuda run`)"

    ```bash
    garuda run -t "Add a docstring to every public function in src/calc/__init__.py"
    ```

    The run prints the model it uses, works until the task is done, prints
    the final answer and exits.

=== "Turn by turn (`garuda chat`)"

    ```bash
    garuda chat --workspace .
    ```

    Type a task at the `task>` prompt. The agent works, answers, and waits
    for the next one.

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

Without `--json` or `--quiet`, the first line a native run prints names the
model and where the choice came from:

```text title="What you should see"
[garuda] reasoning=openrouter/deepseek/deepseek-v4-flash-0731 (builtin)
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

!!! note "Exit code 0 is not a passing test"
    Exit code `0` means the agent's completion was accepted, not that your
    tests pass. Add `--check` for that.

### `garuda chat`

```bash
garuda chat --workspace .
garuda chat --agent plan --workspace .
garuda chat --mode readonly --workspace .
```

- Type a task at the `task>` prompt. The agent works, then waits for the next
  one, keeping the conversation.
- A plain reply ends the turn. Ask a question, and the answer comes back
  without the agent having to finish a task first.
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

## Examples

### Ask a question and change nothing

Use this to learn a codebase you have just cloned. `--no-edits` runs
read-only and also compares the workspace before and after.

```bash
garuda run --no-edits -t "Explain how errors are reported to the user, with file names"
```

### Fix a failing test and prove it

Use this when "done" must mean your test command passes. The budgets keep
the run small.

```bash
garuda run --name fix-cache --deadline-sec 900 --max-turns 30 \
  -t "Fix the flaky test in tests/test_cache.py" --check "python -m pytest -q"
garuda sessions show fix-cache
```

### Use it in a script

Use `--quiet` when a script needs only the final answer, and the exit code
to tell whether the run completed.

```bash
garuda run --quiet --mode readonly -t "List the public functions in src/calc/__init__.py" > functions.txt
echo "exit code: $?"
```

### Plan in chat, approve each risky step

Use chat when you want to see each risky action before it happens.

```bash
garuda chat --workspace . --permission-mode smart
```

At the prompt, type the task, for example `Add a /health endpoint to
src/api/app.py and a test for it`. Answer `y` to the approvals you agree
with.

## In a workflow

A `garuda.yaml` role with `harness: native` runs a step on this harness, as
`garuda run --role NAME` would; nobody answers approvals in an unattended
step. See [Workflows](../workflows/index.md) and
[Harness and workflows together](../guides/harness-and-workflows.md).

## Limits and gotchas

!!! warning "A headless run cannot ask you anything"
    A headless run (`garuda run`, `--bg`, a flow step) has nobody to approve
    anything, so every "ask" becomes a denial. Write rules that allow what
    the task needs, or use `garuda chat`.

!!! note "Other limits"
    - `garuda run` needs a provider key or a configured local model. Without
      one the run is refused before any request, with
      `model.credential_missing`.
    - `--max-turns`, `--max-run-tokens`, `--max-run-cost-usd` and
      `--mcp-config` are native-only; `garuda run` refuses them on an external
      runtime.
    - Closing the terminal under a running `garuda chat` may leave its
      workspace lease held; see [Workspaces](workspaces.md#when-a-run-dies).

## Next steps

<div class="grid cards" markdown>

-   :material-brain: **Models and providers**

    ---

    Choose the model, or point the harness at a local server.

    [:octicons-arrow-right-24: Models and providers](models.md)

-   :material-shield-check: **Permissions**

    ---

    Decide what the agent may do without asking.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-history: **Sessions**

    ---

    Look back at a run, resume it, or run it in the background.

    [:octicons-arrow-right-24: Sessions](sessions.md)

-   :material-tune: **Modes**

    ---

    Read-only, plan and build, and stricter completion checks.

    [:octicons-arrow-right-24: Modes](modes.md)

</div>

More: How it works: [How the native harness runs a task](../how-it-works/native-harness-loop.md) ·
[CLI reference: `garuda run` and `garuda chat`](../reference/cli.md#garuda-run) ·
[Configuration reference](../reference/configuration.md) ·
Tutorials: [Explore safely](../use-cases/explore.md),
[Change code](../use-cases/change-code.md#chat-and-approve-risky-actions-yourself)
