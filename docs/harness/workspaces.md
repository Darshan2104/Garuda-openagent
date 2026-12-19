# Workspaces and sandboxes

Choose where the agent's commands run: on your machine, in tmux, in Docker, in an OS sandbox, or in its own Git worktree.

Three settings decide it. The **workspace** is the directory the agent works
in (`--workspace`, default the current directory). The **workspace kind**
(`--workspace-kind`) decides where its commands execute. **Isolation**
(`--isolation`) decides which Git checkout it edits.

## Before you start

- A project directory, ideally under Git, with existing changes committed.
- Docker installed and running for the `docker` and `remote` kinds, and for
  `garuda sessions merge`.
- tmux 3.2 or newer for the `tmux` kind.

## When to use it

| Situation | Posture |
|---|---|
| Inspect a repository you trust | `--mode readonly` in a local workspace |
| Change a repository you trust | Local workspace, `smart` permissions, and Git |
| Run untrusted repository code | Docker workspace, preferably `--no-network` |
| Keep a visible terminal | `tmux` workspace (same trust as local) |
| Use another Docker host | `remote`, after checking the daemon and mount path |
| Work inside a container you already run | `container` |
| Let two sessions edit one repository | `--isolation worktree` |

```mermaid
flowchart LR
  q1{"Do you trust the code<br/>in this repository?"}
  q1 -->|"no"| docker["Docker workspace<br/>with --no-network"]
  q1 -->|"yes"| q2{"Will two sessions<br/>edit it at once?"}
  q2 -->|"yes"| wt["--isolation worktree"]
  q2 -->|"no"| q3{"Only reading?"}
  q3 -->|"yes"| ro["Local, --mode readonly<br/>or --no-edits"]
  q3 -->|"no"| local["Local, smart permissions"]
  click docker "#docker" "Docker"
  click wt "#git-worktrees" "Git worktrees"
  click ro "#check-that-a-run-changed-nothing" "Check that a run changed nothing"
  click local "#local-and-tmux" "Local and tmux"
```

## Quick example

Pick the kind that fits the job.

=== "Local"

    The default. Commands run as you, in the workspace directory.

    ```bash
    garuda run --workspace . -t "Fix the failing test in tests/test_parser.py"
    ```

=== "Docker"

    Commands run in a container with the workspace mounted at `/workspace`
    and no network.

    ```bash
    garuda run --workspace . --workspace-kind docker --docker-image python:3.12 --no-network -t "Run the test suite"
    ```

=== "OS sandbox"

    Commands run under Bubblewrap (Linux) or Seatbelt (macOS), which limit
    writes and network.

    ```bash
    garuda run --workspace . --workspace-kind sandbox --mode readonly -t "Inspect this project"
    ```

=== "Git worktree"

    The session edits its own checkout on its own branch.

    ```bash
    garuda run --isolation worktree --name docstrings -t "Add docstrings to src/calc"
    ```

## How to use it

### What each control guarantees

**Docker is the isolation boundary** Garuda documents for untrusted workspace
commands. Everything else is a guardrail.

| Control | What it does | What it does not do |
|---|---|---|
| Docker workspace | Runs workspace commands in a resource-limited container | Contain Garuda itself, model traffic, MCP servers or web tools, which run on the host |
| Remote workspace | Runs commands in a container through another Docker daemon | Establish trust in that daemon, or provide its mount path |
| `sandbox` workspace | Uses Bubblewrap (Linux) or Seatbelt (macOS) to limit writes and network | Confine host reads |
| [Permission rules](permissions.md) | Screen tool names and literal path and command arguments | See shell expansion, or everything a broad read returns |
| Native `readonly` mode | Denies write tools and non-inspection commands | Act as a sandbox, or hold MCP tools to read-only |
| Git worktree | Gives a session its own checkout and branch | Stop the agent reaching anything else your user can |
| Workspace lease | Refuses a second editing session on the same workspace | Isolate the process |

Model access is a separate trust decision: task text and tool results reach
your model provider whatever the workspace.

### Local and tmux

`local` (the default) runs tools as you, in the workspace directory. `tmux`
does the same through a visible tmux session (tmux 3.2 or newer), and adds the
`tmux_exec` and `tmux_capture` tools. Both can reach anything your user can,
unless a permission rule refuses the literal request.

```bash
garuda run --workspace /path/to/project --workspace-kind tmux --permission-mode smart -t "Run the tests and fix the failure"
```

- Keep the workspace in version control and check existing changes first.
  Garuda records the starting state, so the session's changes stay separate
  from what was already there.
- Don't use a broad directory such as your home directory as the workspace.
- Managed tmux panes use Bash with startup files skipped and history expansion
  off. Raw keys sent with `marker_polling: false` go to whatever runs in the
  pane, so in `smart` mode those containing history references ask first.

### OS sandbox

```bash
garuda run --workspace . --workspace-kind sandbox --mode readonly -t "Inspect this project"
garuda run --workspace . --workspace-kind sandbox --allow-network -t "Fetch dependencies and run the tests"
```

- Network for sandboxed commands is denied by default; `--allow-network`
  permits it for one run.
- With no OS backend the run refuses. `--allow-unsandboxed` turns that refusal
  into unconfined host execution: an availability escape hatch, not a boundary.
- macOS Seatbelt restricts writes and network but cannot confine host reads.
  On Linux, availability depends on user-namespace settings.

### Docker

```bash
garuda run --workspace . --workspace-kind docker --docker-image python:3.12 --no-network -t "Run the test suite"
```

| Setting | Default | Change with |
|---|---|---|
| Mount point | `/workspace` | — |
| Image | `ubuntu:22.04` | `--docker-image` |
| Memory | 2 GiB | `--docker-memory` |
| CPUs | 2 | `--docker-cpus` |
| Network | Bridged | `--no-network` (Docker's `none` network) |

- If the container cannot start (an image that cannot be pulled, an
  unreachable daemon), the run refuses before any prompt with
  `Error: workspace.start_failed: ...` (exit 2) and releases its lease.
- Network flags govern commands inside the container only. Garuda's model
  calls and `web_fetch`/`web_search` still go out from the host.
- MCP servers start on the host, and Garuda discovers a repository's own
  `.agent/mcp.json` or `.cursor/mcp.json`. For an untrusted repository, point
  `--mcp-config` at an empty file outside it:

```bash
echo '{}' > ~/empty-mcp.json
garuda run --workspace . --workspace-kind docker --no-network --mcp-config ~/empty-mcp.json -t "Run the test suite"
```

An agent definition can set the same with `workspace.kind` and
`workspace.docker.image`, `.network`, `.memory`, `.cpus`; a project agent's
limits can only narrow what you grant.

### Remote Docker

```bash
garuda run --workspace /srv/project --workspace-kind remote --docker-host ssh://builder.example --no-network -t "Run the test suite"
```

The `remote` kind sends Docker commands to `--docker-host` or `DOCKER_HOST`.
The workspace path is passed as a bind mount, so it must exist **on the
daemon's host**; Garuda copies nothing there. A Docker daemon is a privileged
control surface: use only a daemon and SSH or TLS setup you trust.

### An existing container

```bash
garuda run --workspace-kind container --container my-dev --container-workdir /app -t "Run the tests"
```

Every native tool runs inside a container that is already running. Garuda
attaches only; it never creates, stops or removes it. It is not a sandbox: the
agent gets the container's own mounts, network and user, and `--no-network`
and the Docker limits do not apply. The host `--workspace` only anchors the
session, so no session diff is attributed and host acceptance checks are
refused. `garuda chat` does not offer this kind.

### Git worktrees

`--isolation` chooses which checkout a session edits, and combines with any
kind:

| `--isolation` | The session edits |
|---|---|
| `shared` (default) | Your checkout. A second editing session is refused while the first holds the lease |
| `worktree` | Its own linked worktree on a `garuda/<session>` branch under `~/.agent/worktrees/`, made from your last commit |
| `auto` | A worktree only while another session is editing this repository |

```bash
garuda run --isolation worktree --name docstrings -t "Add docstrings to src/calc"
garuda sessions merge docstrings --check "python -m pytest -q"
garuda sessions remove-worktree docstrings
```

- Uncommitted changes in your checkout are not carried into a new worktree,
  and the repository needs at least one commit.
- `garuda sessions merge` never changes your checkout. It snapshots the
  worktree (uncommitted edits included), previews the merge into your branch
  (or `--into BRANCH`), runs every `--check` (at least one is required) in
  Docker against the merged tree (read-only, no network, as your user, never
  root; default image `python:3.12-slim`, change with `--image`), then
  publishes `refs/garuda/integration/<session>` and prints the
  `git merge --ff-only` command for you to run. Without Docker it refuses.
- `garuda sessions remove-worktree` refuses while the work is unpublished;
  `--force` removes it anyway.
- A worktree is a separate place to edit, not confinement: the agent still
  runs as you.

### Check that a run changed nothing

```bash
garuda run --no-edits -t "Explain how errors are reported to the user"
```

`--no-edits` runs with read-only permissions and, once the run and everything
it started have exited, compares the workspace with a manifest taken before:
every file (ignored ones too) with its mode, symlink target and change time,
plus the repository's refs, `HEAD`, hooks, config and staged entries. If
anything differs, or the comparison could not finish, the run reports
**changes detected**, withholds its output, exits `3` and records the changed
paths. Nothing is reverted. It also catches changes made by other processes.
`--no-edits` checks in place, so it cannot be combined with `--isolation`.

### When a run dies

Each editing session holds a **lease** on its workspace, and each run holds a
**slot** in its runtime's
[capacity](../features/usage-and-limits.md#runtime-capacity). If a run's
process dies, Garuda cannot prove its commands also stopped, so it keeps both
held rather than let a second run edit beside a possible leftover process:

- `garuda sessions` shows the session as `crashed`, and `garuda doctor` lists
  the held lease (`lease.stale`) and slot (`capacity.stale`).
  `garuda sessions show ID --json` lists both, including the slots of a flow's
  steps.
- Later editing runs on that workspace are refused; read-only and
  `--no-edits` runs still work. Meanwhile you can work in a worktree, which
  takes its own lease.
- `garuda runtime recover --session ID` releases both once it proves the owner
  is gone: its process has exited, its recorded child processes are stopped,
  and no process it started is still running (each carries the owner's
  `GARUDA_OWNER_LINEAGE` token, checked through `/proc` on Linux and `ps` on
  macOS). A running owner is never evicted, and a lease or slot its owner
  quarantined stays held. Don't delete lease or capacity records by hand.

Stopping with ++ctrl+c++, `garuda sessions cancel` or the dashboard's Stop
releases both. A hard kill, or closing the terminal under a running
`garuda chat`, may not. A hard kill of only a flow step's or dashboard run's
role worker is different: its supervisor still proves the worker's process
tree has stopped, so the step fails and the run releases both itself. How
ownership and quarantine work is described for contributors in
[Architecture: conventions](../ARCHITECTURE.md#conventions).

### Before you run

- [ ] Pick the smallest workspace that does the job.
- [ ] Check existing Git changes, and secrets, in it.
- [ ] Decide whether host execution is acceptable; otherwise use Docker.
- [ ] Decide whether commands need network access.
- [ ] Start with `readonly` or `smart`, not `auto` or `yolo`.
- [ ] Review the project's hooks, tools, MCP commands and instructions; for an
      untrusted repository pass an empty `--mcp-config`.
- [ ] Add `--check COMMAND`, or `--no-edits` when nothing may change.
- [ ] Afterwards, inspect `garuda sessions show latest` and the diff.

## Examples

### Run an untrusted repository's tests

Use this for a repository you have just cloned and do not trust. Commands
run in Docker with no network, and the empty MCP file stops the repository's
own MCP servers from starting on your host.

```bash
echo '{}' > ~/empty-mcp.json
garuda run --workspace . --workspace-kind docker --docker-image python:3.12 --no-network \
  --mcp-config ~/empty-mcp.json -t "Run the test suite and summarize the failures"
```

### Let two tasks edit one repository

Use this when a second task should not wait for the first. Each session gets
its own worktree and branch; you check and merge each one when it is done.

```bash
garuda run --bg --isolation worktree --name docstrings -t "Add docstrings to src/calc"
garuda run --bg --isolation worktree --name type-hints -t "Add type hints to src/calc"
garuda sessions
garuda sessions merge docstrings --check "python -m pytest -q"
```

### Prove that a question changed nothing

Use this when a run must leave the project exactly as it was.

```bash
garuda run --no-edits -t "Explain how errors are reported to the user"
echo "exit code: $?"   # 3 means the workspace changed and the output was withheld
```

## In a workflow

External harnesses run only in a `local` workspace; a read-only external role
runs in a Docker confinement image instead. A flow can run in its own worktree
(`isolation: worktree`). These are workflow settings; see
[Workflows](../workflows/index.md). Native roles use the workspace kinds on
this page.

## Limits and gotchas

!!! warning "Some things always run on the host"
    With any kind, Garuda itself, model calls, MCP servers, web tools and
    project hooks or tools run on the host. Docker contains the agent's
    workspace commands, not these.

!!! warning "The OS sandbox is not full confinement"
    - The OS sandbox does not stop reads of host files.
    - `--allow-unsandboxed` removes the sandbox rather than falling back to
      one.

!!! note "A worktree is not confinement"
    A worktree is a separate place to edit. The agent still runs as you and
    can reach anything else your user can.

## Next steps

<div class="grid cards" markdown>

-   :material-shield-check: **Permissions**

    ---

    Screen each tool call inside the workspace you picked.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-history: **Sessions**

    ---

    Merge a worktree session, or recover a crashed one.

    [:octicons-arrow-right-24: Sessions](sessions.md)

-   :material-check-decagram: **Budgets and checks**

    ---

    Add `--check` so the result is verified, not assumed.

    [:octicons-arrow-right-24: Budgets and acceptance checks](budgets-and-checks.md)

</div>

More: How it works: [How workspaces isolate commands](../how-it-works/workspaces.md) ·
[CLI reference: `garuda run`](../reference/cli.md#garuda-run) ·
[`garuda sessions merge`](../reference/cli.md#garuda-sessions-merge) ·
Tutorials: [Run untrusted code in Docker](../use-cases/change-code.md#run-untrusted-code-in-docker),
[Let two tasks edit at once](../use-cases/parallel.md#let-two-tasks-edit-at-once) ·
[Configuration reference](../reference/configuration.md)
