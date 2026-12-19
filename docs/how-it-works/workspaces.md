# How workspaces isolate commands

Where the agent's shell commands and file edits actually run, what each workspace kind does and does not contain, and how a worktree session's work gets back into your branch.

```mermaid
flowchart LR
  tools["bash, read_file, edit and the other tools"] -- "call" --> env["Environment: one small interface"]
  env -- "local" --> local["A subprocess on your machine: path checks only"]
  env -- "sandbox" --> sandbox["The same, inside an OS sandbox: bubblewrap or Seatbelt"]
  env -- "tmux" --> tmux["One long-lived shell in a tmux pane"]
  env -- "docker, remote, container" --> docker["docker exec inside a container"]
  click local "../../harness/workspaces/#local-and-tmux" "Local and tmux"
  click sandbox "../../harness/workspaces/#os-sandbox" "OS sandbox"
  click tmux "../../harness/workspaces/#local-and-tmux" "Local and tmux"
  click docker "../../harness/workspaces/#docker" "Docker"
```

## In one paragraph

Tools never start processes themselves. They call one small interface, the environment, and the workspace kind you choose decides what is behind it: a plain subprocess, an OS sandbox, a tmux shell or a container. That is why one setting moves a whole run into Docker. Only the sandbox and the container kinds contain what a command can touch; `local` and `tmux` check file-tool paths and nothing more. A Git worktree gives a session its own place to edit, and `garuda sessions merge` brings that work back through a checked ref without changing your checkout.

**In brief**

- Tools never start processes themselves. They call one small interface, the *environment*, and the workspace kind decides what is behind it.
- `local` runs on your machine with path checks only. `sandbox` adds an OS sandbox. `tmux` keeps one long-lived shell. `docker`, `remote` and `container` run inside a container.
- Every command runs in its own process group, and a timeout kills the whole group.
- A worktree session edits its own Git worktree. A worktree is a separate place to edit, not confinement.
- `garuda sessions merge` checks the merged result in a locked-down container and publishes a ref. It never changes your checkout.

## The environment interface

`garuda/workspace/protocol.py` defines `Environment`. It has four operations and a root path:

- `execute(command, timeout, cwd)` runs a shell command and returns its exit code and output.
- `read_file(path)` and `read_bytes(path, max_bytes=...)` read files under the backend's path rules.
- `write_file(path, content)` writes a file.
- `workspace_root` names the directory everything is relative to.

The bash tool calls `execute`; `read_file`, `edit` and the other file tools call the read and write methods. Nothing in a tool knows whether it is talking to your laptop or to a container. That is why one setting can move a whole run into Docker.

## Choosing a kind

`create_workspace` in `garuda/workspace/factory.py` builds the environment from `--workspace-kind`:

| Kind | Where commands run | What it contains |
| --- | --- | --- |
| `local` | your machine, in the workspace directory | file tools refuse paths outside the root; commands are not contained |
| `sandbox` | your machine, under bubblewrap (Linux) or Seatbelt (macOS) | writes, network and environment variables; on Linux also reads |
| `tmux` | one persistent tmux session | same as `local`, but shell state persists between commands |
| `docker` | a container Garuda starts, workspace mounted at `/workspace` | everything outside the mount, plus memory, CPU and process limits |
| `remote` | a container on the Docker daemon named by `DOCKER_HOST` | as `docker`, on another host |
| `container` | a container someone else started (`--container NAME_OR_ID`) | whatever that container already provides; Garuda only attaches |

The diagram at the top of the page shows the same split.

## Local: path checks and process groups

`LocalEnvironment` in `garuda/workspace/local.py` is the base case.

**Paths.** `resolve_workspace_path` in `garuda/workspace/paths.py` normalises a path lexically and refuses one that climbs out of the root, such as `../etc/passwd` or `/etc/passwd`. It does **not** resolve symlinks first. An in-workspace link such as `data -> /mnt/data` is followed by `read_file` just as `bash` would follow it. Containing symlink targets is the sandbox's job, not the resolver's. One exception: an absolute path that reaches the workspace through a symlinked ancestor, such as macOS `/tmp -> /private/tmp` or `/var -> /private/var`, is accepted and re-anchored onto the resolved root. Only that ancestor is resolved; the rest of the path stays lexical, and a path that resolves outside the root is still refused. This is a guardrail, not a sandbox boundary.

**Commands.** Each command starts as a new session (`start_new_session=True`), so its process id is also its process-group id. The default timeout is 120 seconds. On timeout or cancellation Garuda kills the whole group with `SIGKILL`, so test runners, dev servers and their children do not linger holding ports or locks. Reading the remaining output is limited to 5 seconds, so a grandchild that kept the pipe open cannot hang the turn.

A relative `cwd` resolves against the workspace root, not against the directory Garuda was started from, which matches the container kinds. An opt-in persistent shell keeps the working directory and environment variables between calls. Each command in the persistent shell runs with standard input at `/dev/null`, so a command that reads input (`cat`, `tee`, `read`) sees end-of-file and returns its own exit status instead of consuming later commands.

The bash tool can also limit a command by what remains of the run's time budget: by default one command may use at most half of the remaining time.

## Sandbox: an OS sandbox around each command

`SandboxEnvironment` in `garuda/workspace/sandbox.py` wraps each command for the backend it detects. The builders are in `garuda/workspace/sandbox_policy.py`.

1. **Detect a backend.** `bwrap` on Linux, `sandbox-exec` on macOS. If neither exists, the run fails with an error instead of silently running unconfined. `--allow-unsandboxed` lets it run unconfined, with environment variables still scrubbed.
2. **Scrub the environment.** Only an allowlist passes through (`PATH`, `HOME`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TERM`, `TZ`, `TMPDIR`, `PWD`). API keys, tokens and SSH agent sockets are not on it.
3. **Block the network.** bubblewrap gets `--unshare-net` and Seatbelt gets a `deny network*` rule, unless the run passes `--allow-network`.
4. **Limit the filesystem.** bubblewrap binds `/usr`, `/bin`, `/sbin`, `/lib`, `/lib64`, `/etc` and `/opt` read-only (those that exist) and the working directory read-write. Nothing else on the host is visible.

On macOS there is a known gap. Seatbelt cannot express "allow reads, except under these paths" reliably, so a sandboxed command **can read** host files outside the workspace, such as `~/.ssh`. It cannot write outside the workspace, cannot reach the network by default, and does not see the scrubbed variables. Garuda logs a warning once per process when this backend is active.

## tmux: one persistent shell

`TmuxEnvironment` in `garuda/workspace/tmux.py` starts a tmux session named `garuda-<id>` (tmux 3.2 or newer) and types each command into its pane. Shell state such as the current directory, a sourced virtual environment, or a running REPL survives between commands.

A pane has no "command finished" signal, so Garuda wraps each command so that, when it ends, it prints a marker containing a sequence number and the exit code. The typed text splits the marker in two (`'__CMD''END__'`), so the poller can only match the printed output, not the echoed command line. A command with unbalanced quotes is refused up front, because it would leave the shell waiting for more input and the marker would never print.

## Docker, remote and attached containers

`DockerWorkspace` in `garuda/workspace/docker.py` starts one long-lived container:

```text
docker run -d --init --name garuda-<id> -v <workspace>:/workspace -w /workspace \
  --memory 2g --cpus 2 --pids-limit 512 --network bridge \
  --security-opt no-new-privileges:true <image> sleep infinity
```

`--init` puts a small init process at PID 1 so that finished background tasks (`bash_background`) are reaped. An attached container often has no such init; there `task_output` counts a process group whose members are all zombies as finished, so a completed task still reads as `exited`.

Those limits are the defaults in `DockerLimits`; `--docker-memory`, `--docker-cpus` and `--no-network` change them (`--no-network` sets `--network none`). The default image is `ubuntu:22.04`.

Each command then runs through `docker exec ... bash -lc`, wrapped in `timeout --kill-after=5s <N>s` **inside** the container. Killing the local `docker exec` client does not stop the process in the container, so the in-container timeout is the real limit. The local client waits 15 seconds longer as a backstop.

`remote` does the same against the daemon in `DOCKER_HOST` (`garuda/workspace/remote.py`). The bind mount then refers to a path on the remote host, so Garuda cannot compute a local diff of what changed.

`container` (`garuda/workspace/attached.py`) attaches to a running container: a dev container, a CI service, a task container. All tools, file tools included, go through `docker exec` as the container's own user, so files keep their owner and mode. Garuda never creates, stops or removes an attached container. A relative `cwd` for `bash` resolves against the attach workdir (`--container-workdir`, else the image `WORKDIR`), the same root the file tools use.

### Executors outside the process tree

A tmux pane belongs to the tmux server and a container belongs to the Docker daemon. Neither is a child of the Garuda process, so if Garuda is killed, they keep running. `garuda/workspace/executors.py` therefore records each one next to the workspace leases **before** it starts, and removes the record only after a clean stop. Recovery will not release a dead owner's workspace lease while a recorded executor might still be running. "Gone" requires a positive "no such session" or "no such container" answer from the recorded server.

## Workspace evidence

Before the first prompt, `garuda/workspace/evidence.py` records a baseline of the workspace, and after the run it records the change set (the *delta*). A verifier compares against that baseline, so earlier uncommitted work is not mistaken for the agent's.

This is possible only when the host path *is* the tree the agent changes: `local`, `sandbox`, `tmux` and `docker` qualify. For `remote` and `container`, the host path says nothing about what changed, so the delta is recorded as `unsupported_nonlocal`, never as an empty change set.

## Worktree sessions

`--isolation` decides **where** a session edits (`garuda/workspace/worktrees.py`):

- `shared` edits the workspace itself. A second editing session is refused by the workspace lease.
- `worktree` creates a linked Git worktree on its own `garuda/<session-id>` branch, in a `worktrees` folder next to your user-level settings. The branch is created with a create-only ref update, so two sessions cannot claim the same name. The worktree is added with Git hooks and filters disabled.
- `auto` uses `shared` when nobody else is editing the workspace, and a worktree otherwise.

Uncommitted changes in your checkout are **not** copied into a new worktree. The session record notes that they existed and stores a fingerprint of them. A worktree needs a `local` workspace kind, and a resumed session goes back to the worktree it ran in.

A worktree keeps two sessions from editing the same files. It does not stop a command from touching anything else your user can reach. For that, combine it with `sandbox` or a container.

## Checked merge

```bash
garuda sessions merge <session> --check "pytest -q"
```

`merge_session` brings a worktree session's work back without touching your checkout:

```mermaid
sequenceDiagram
    participant G as garuda sessions merge
    participant R as repository
    participant C as check container
    G->>R: lock integration for this repository
    G->>R: snapshot the worktree (uncommitted edits too) into a commit
    G->>R: merge-tree --write-tree into the destination branch
    Note over G: conflicts? refuse
    G->>C: run each --check on the merged tree (read-only, no network)
    Note over G: no checks, no Docker, or a failed check? refuse
    G->>R: re-check both refs, publish the integration ref
    G-->>G: print the git merge --ff-only command to apply it
```

Each check runs in a fresh container: `--network none`, `--read-only`, the merged tree mounted read-only at `/src`, all capabilities dropped, `no-new-privileges`, a 256 MB `/tmp`, and your own uid and gid. The default image is `python:3.12-slim` and the default timeout is 600 seconds. At least one `--check` is required, and a check on the host is never used as a substitute when Docker is missing. If the destination branch moves while the checks run, the merge refuses.

The result is a ref, `refs/garuda/integration/<session>`, plus the `git merge --ff-only` command to apply it. You decide when to move your branch. `garuda sessions remove-worktree <session>` deletes the worktree once its work is published.

## Related guardrails

- **`no-edits`** (`garuda/workspace/no_edits.py`) asks a step not to change files, denies its edit requests, and then compares the whole workspace with a manifest taken before the run. Any difference withholds the step's output. It is a guardrail, not confinement: nothing physically stops a write.
- **Read-only external harnesses** (`garuda/workspace/confined_acp.py`) run only in Docker with the source mounted read-only, as a non-root user with no capabilities. If that cannot be proved, the run refuses with `workspace.readonly_unenforced`. The one exception is the user's opt-in separated tier for flow steps (`harnesses.<id>.readonly_without_docker: copy`, no image): the step runs on the host against a throwaway copy of the workspace snapshot and is labelled `separated`, never confined ([details](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier)).

## Why it works this way

- **One interface, many backends.** Because tools only see `Environment`, containment is a property of the run, not of each tool, and adding a backend does not touch the tools.
- **Fail loudly.** A missing sandbox backend, a missing Docker for merge checks, or an unproven read-only mount refuses the run. A safety feature that silently turns itself off is worse than none.
- **Kill the whole tree.** Process groups, in-container timeouts and executor records all exist because agents start long-running children, and an orphaned dev server or test runner keeps holding ports, locks and CPU.
- **You own your branch.** Merge publishes a ref and prints a command. It never moves your checkout, so a bad result costs you nothing until you choose to apply it.

## Next steps

<div class="grid cards" markdown>

-   :material-lan-connect: **Next explainer: how Garuda drives another harness over ACP**

    ---

    Running Claude Code, Codex and other agents as child processes.

    [:octicons-arrow-right-24: Read it](acp.md)

-   :material-folder-cog: **How-to: workspaces**

    ---

    Choose a workspace kind and see what each one guarantees.

    [:octicons-arrow-right-24: Workspaces](../harness/workspaces.md)

-   :material-source-branch: **How-to: Git worktrees**

    ---

    Let two sessions edit one repository, then merge with a check.

    [:octicons-arrow-right-24: Git worktrees](../harness/workspaces.md#git-worktrees)

-   :material-check-decagram: **How checked flows prove the result**

    ---

    The workflow side: evidence and checks bound to the exact candidate.

    [:octicons-arrow-right-24: Read it](checked-flows.md)

</div>

Also: [how sessions are recorded and resumed](sessions.md) (leases and worktree sessions on disk), [how a tool call gets screened](permissions.md) (the checks that run before a command reaches the environment).
