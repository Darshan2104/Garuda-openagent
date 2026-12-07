# Safety and workspaces

This page is for anyone deciding where Garuda may run commands and what it may
change: which workspace kind, isolation, run mode and permission mode to pick,
and what each one does and does not guarantee. Garuda has several controls, and
they don't give the same guarantee. Choose the workspace boundary first, then
the run and permission modes for behavior inside it.

!!! abstract "At a glance"
    - **Docker is the isolation boundary** Garuda documents for untrusted
      workspace commands. Every other control is a guardrail.
    - Garuda itself, model calls, MCP servers, `web_fetch`/`web_search`, and any
      project tools or hooks run on the host, even with a Docker workspace.
    - Native permission rules and read-only mode screen what the agent
      **asks** to do. Native read-only has
      [known gaps](#read-only-mode-limits).
    - [Read-only ACP runs](#read-only-external-harnesses-run-in-docker) require
      a Docker container with a read-only workspace mount.
    - The OS sandbox limits writes and network. It does **not** stop host reads.
    - Model traffic always leaves from the host, whatever the workspace.
    - External (ACP) harnesses act with their own authority.

## Choose a posture

```mermaid
flowchart TD
  trust{"Do you trust the code<br/>and its dependencies?"}
  trust -- yes --> edits{"Should Garuda<br/>change files?"}
  edits -- no --> ro["Local + --mode readonly"]
  edits -- yes --> smart["Local + smart permissions<br/>and Git"]
  trust -- no --> net{"Do commands need<br/>network?"}
  net -- no --> dockernone["--workspace-kind docker --no-network"]
  net -- yes --> docker["--workspace-kind docker"]
  click ro "#run-modes-and-permission-modes"
  click smart "#local-and-tmux-workspaces"
  click dockernone "#docker-workspace"
  click docker "#docker-workspace"
```

| Situation | Recommended posture |
|---|---|
| Inspect a repository you trust | `--mode readonly` in a local workspace |
| Modify a repository you trust | Local workspace with `smart` permissions and Git |
| Run untrusted repository code | Docker workspace, preferably without network |
| Keep a visible host terminal | tmux workspace; treat it like local execution |
| Use another Docker host | Remote workspace, after verifying the daemon and mount path |
| Let two sessions edit one repository | `--isolation worktree`: a separate checkout, [not confinement](#git-worktrees-a-separate-checkout-not-confinement) |
| Launch an external coding harness | Review the [ACP authority limits](#dashboard-and-external-runtimes) first |

```bash
garuda run --workspace /path/to/project --mode readonly -t "Map the project without changing it"
```

Model access is a separate trust decision. Task text and tool results can reach
the selected provider even when workspace writes and command networking are
disabled.

## Controls and guarantees

| Control | What it does | What it does not do |
|---|---|---|
| Docker workspace | Runs workspace commands in a resource-limited container | Contain Garuda itself, model traffic, MCP servers, or web tools, which run on the host |
| Remote workspace | Runs commands in a container through another Docker daemon | Establish trust in that daemon, or provision its mount path |
| `sandbox` workspace | Uses Bubblewrap or macOS Seatbelt to reduce write and network reach | Confine general host reads |
| Permission rules | Screen tool names and literal path and command arguments | See shell expansion, or everything a broad read returns |
| Native `readonly` mode | Denies Garuda's write tools and shell commands not classified as side-effect-free | Act as a sandbox, or hold MCP tools to read-only |
| Git worktree (`--isolation worktree`) | Gives a session its own checkout and `garuda/<session>` branch | Stop the agent reading or writing anywhere else your user can |
| Workspace lease | Refuses a second editor of a workspace across `garuda run`, `garuda chat`, dashboard chats, `serve`, the SDK, recipes, and runtime sessions | Isolate the process |

Permission rules and OS sandbox policies are useful defense in depth. Don't
describe or treat them as equivalent to containment.

Path deny/ask rules always normalize Unicode to NFC and then casefold both
patterns and operands, on every platform. `.env` and `.ENV`, or
`secrets/key.pem` and `SECRETS/key.pem`, receive the same rule decision for file
tools, new writes, search/ls and literal shell operands. Canonically equivalent
Unicode spellings also share a decision. This deliberately over-denies distinct
files on case-sensitive filesystems (including Linux); filesystem entries cannot
disable folding. Operands are normalized once per check, before matching rules.
Broad search results and shell indirection remain outside argument screening.

### When a run dies: leases and slots stay held

Each editing session holds a **lease** on its workspace, and each run holds a
**slot** in its runtime's [capacity](configuration.md#runtime-capacity). If a
run's process dies, Garuda can't prove that the commands it started have also
stopped, so it keeps both held rather than let a second run edit alongside a
possible leftover process:

- `garuda sessions` shows the session as `crashed`, and `garuda doctor` lists
  the held lease (`lease.stale`) and slot (`capacity.stale`). `garuda sessions
  show ID --json` lists both, including the slots of a flow's steps.
- Later editing runs on that workspace are refused. Read-only and
  `--no-edits` runs still work.
- `garuda runtime recover --session ID` releases both once it proves the
  owner is gone: its pid has exited or been reused, its recorded child
  processes are stopped, and no process it started is still running (each
  carries the owner's `GARUDA_OWNER_LINEAGE` token, checked through `/proc`).
  A running owner is never evicted, and a lease or slot that its owner
  quarantined stays held. Until then, run in a separate worktree
  (`--isolation worktree`), which takes its own lease.
- Don't delete lease or capacity records by hand to force a run.

Stopping a run with ++ctrl+c++, `garuda sessions cancel` or the dashboard's
Stop lets Garuda clean up and release both. A hard kill, or closing the
terminal under a running `garuda chat`, may not. A hard kill of only a flow
step's or dashboard run's role worker is different: its supervisor still
proves that the worker's whole process tree has stopped, so the step fails and
the run releases both itself. If the worker had asked to keep them, or that
proof is missing, they stay quarantined. How ownership, borrowing and
quarantine work is described for contributors in
[Architecture → conventions](../ARCHITECTURE.md#conventions).

## Local and tmux workspaces

`local` runs tools as you, in the selected directory. `tmux` does the same
through a visible tmux session. Both can reach anything your user can, unless
a permission rule refuses the literal request. Managed tmux panes use Bash with
startup profiles and rc files skipped, history expansion disabled, and no user
history file. Ordinary `tmux_exec` commands reach the pane single-quoted, so `!`
is never history-expanded and needs no approval. Raw keys sent with
`marker_polling: false` go to whatever is running in the pane, so in smart mode
those containing unquoted or double-quoted history references require approval
even if an allow prefix matches. tmux workspaces need tmux 3.2 or newer.

- Keep the workspace in version control and check existing changes before a
  run.
- Don't use a broad directory, such as your home directory, as the workspace.
- Garuda records the starting state, so the session's work stays separate from
  changes that were already there.

```bash
garuda run --workspace /path/to/project --workspace-kind tmux --permission-mode smart -t "Run the tests and fix the failure"
```

## OS sandbox workspace

The `sandbox` kind uses the available OS backend and refuses to start when
there isn't one.

```bash
garuda run --workspace . --workspace-kind sandbox --mode readonly -t "Inspect this project"
garuda run --workspace . --workspace-kind sandbox --allow-network -t "Fetch dependencies and run the tests"
```

- Network for sandboxed commands is **denied** by default. `--allow-network`
  permits it for one run.
- `--allow-unsandboxed` turns an unavailable-backend refusal into unconfined
  host execution. It is an availability escape hatch, not a fallback boundary.
- macOS Seatbelt restricts writes and network by policy but can't safely
  confine general host reads.
- On Linux, availability can depend on user-namespace and host security
  settings.

## Docker workspace

Use a local Docker workspace for untrusted code:

```bash
garuda run --workspace . --workspace-kind docker --docker-image python:3.12 --no-network -t "Run the test suite"
```

| Setting | Default | Change with |
|---|---|---|
| Mount point | `/workspace` | — |
| Image | `ubuntu:22.04` | `--docker-image` |
| Memory | 2 GiB | `--docker-memory` |
| CPUs | 2 | `--docker-cpus` |
| Network | Bridged | `--no-network` switches to Docker's `none` network |

If the container cannot start (an image that cannot be pulled, an unreachable
or refused `--docker-host`), the run refuses before any prompt with one line,
`Error: workspace.start_failed: ...` (exit 2). The session is recorded as
failed and its workspace lease released, so the next run can start at once.

These network flags govern commands inside the workspace. They don't stop
Garuda itself from calling the model provider, or `web_fetch` and `web_search`
from fetching pages, so don't use them to claim the agent is offline.

MCP servers start on the host, and Garuda discovers a repository's own
`.agent/mcp.json` or `.cursor/mcp.json` automatically. For an untrusted
repository, point `--mcp-config` at an empty config outside it:

```bash
echo '{}' > ~/empty-mcp.json
garuda run --workspace . --workspace-kind docker --no-network --mcp-config ~/empty-mcp.json -t "Run the test suite"
```

## Remote Docker workspace

The `remote` kind sends Docker commands to `--docker-host` or `DOCKER_HOST`:

```bash
garuda run --workspace /srv/project --workspace-kind remote --docker-host ssh://builder.example --no-network -t "Run the test suite"
```

- Garuda passes the resolved workspace path as a bind mount. That path must
  exist **on the daemon's host**; Garuda does not copy files there.
- Docker authentication and transport trust stay with the Docker CLI.
- A Docker daemon is a privileged control surface. Use only a daemon and an
  SSH or TLS setup you trust.

## Attached container workspace

The `container` kind runs every native tool inside a container that is
already running, and never creates, stops or removes it:

```bash
garuda run --workspace-kind container --container my-dev --container-workdir /app -t "Run the tests"
```

- It is not a sandbox: the agent gets the container's own mounts, network and
  user. `--no-network` and the Docker limits do not apply.
- The host `--workspace` only anchors the session; no session diff is
  attributed, and host acceptance checks are refused.
- After a hard kill, the lease stays held until the container is stopped or
  restarted, or you check `docker top` for leftover commands and remove the
  executor record the refusal names. Garuda never suggests removing the
  container. See [the use case](../use-cases/change-code.md#work-inside-a-container-that-is-already-running).

## Git worktrees: a separate checkout, not confinement

`--workspace-kind` chooses where commands run. `--isolation` chooses which
checkout a session edits, and combines with any kind:

| `--isolation` | The session edits |
|---|---|
| `shared` (default) | Your checkout. A second editing session is refused while the first holds the lease |
| `worktree` | Its own linked Git worktree on a `garuda/<session>` branch, made from your last commit |
| `auto` | A worktree only while another session is editing this repository, else your checkout |

```bash
garuda run --isolation worktree --name docstrings -t "Add docstrings to src/calc"
garuda sessions merge docstrings --check "python -m pytest -q"
garuda sessions remove-worktree docstrings
```

- Uncommitted changes in your checkout are not carried into a new worktree.
  The repository needs at least one commit.
- External harnesses accept `--isolation` too. `--no-edits` refuses it
  (`config.conflict`): a no-edits run is checked in place.
- `garuda sessions merge` never changes your checkout. It runs every `--check`
  (at least one is required) in Docker against the merged tree, read-only,
  without network and as you (never root; default image `python:3.12-slim`,
  `--image` to change it),
  then publishes `refs/garuda/integration/<session>` with the
  `git merge --ff-only` command for you to run. Without Docker it refuses.
- `garuda sessions remove-worktree` refuses while the work is unpublished;
  `--force` removes it anyway.
- A flow runs in its own worktree with `isolation: worktree` in `garuda.yaml`
  or `garuda flow run NAME --isolation worktree`.

The agent in a worktree still runs as you and can reach your checkout and the
rest of the machine. Details: [Worktree sessions](sessions-and-flows.md#worktree-sessions)
and [Check and merge a worktree session](../use-cases/parallel.md#check-and-merge-a-worktree-session).

## Run modes and permission modes

In the native runtime, run mode chooses completion checks. Permission mode decides how tool requests
are screened. Settings apply in this order, later ones winning: configuration
defaults, the run-mode preset, explicit profile fields, then explicit CLI flags.
`--mode readonly` forces read-only permissions over a profile, but a later
explicit `--permission-mode` still wins.

| Permission mode | Behavior |
|---|---|
| `smart` | Applies tool, path, and command rules; refuses dangerous commands and asks for risky ones |
| `readonly` | Allows inspection tools and side-effect-free shell commands; denies Garuda's write tools. Ignores `bash_rules` |
| `auto` | Allows every request. Only per-tool `tool_rules` apply; path rules, bash rules, and built-in refusals are skipped (currently the same as `yolo`) |
| `yolo` | Same as `auto`. Use only inside a boundary you trust independently |

Read-only shell screening checks arguments and environment overrides as well
as program names. Output-file arguments, program-execution options and unsafe
loader or executable-search overrides are refused. Command working directories
also obey path rules; persistent-shell directories are passed as literal paths.
Tree's recursive HTML output (`-R`) is refused alongside explicit output paths.
Smart mode screens both original and joined shell continuations. Raw path tokens
and raw root/home-removal checks are enforced independently of comment parsing.
A denied `.env` path mentioned in a comment can therefore refuse the request;
comment interpretation never hides a raw refusal. Heredoc fallback screening
splits only at literal newlines, preserving other whitespace inside shell words.
Recursive force-removal of root or home-wide targets such as `~/*` and `$HOME/*`
is refused rather than offered for approval.
Incomplete tokenization still requires approval when no hard refusal applies.
An allow prefix must match both command spellings; a multiline command may still
need approval under an ask rule. Apostrophes in ordinary comments remain usable
when the raw command does not contain a denied path or hard refusal.
Path rules normalize `./`, `..`, absolute paths and physical workspace aliases
against the workspace root. Relative patterns apply to workspace contents: a
`**/build/**` rule refuses `build/key` but permits `src/a.py` even when the
workspace itself lives beneath a directory named `build`. Absolute rules still
apply to absolute paths, and outside paths retain literal and absolute checks.
Image and document readers follow the environment's file-path policy, including
local workspace confinement. Web fetches reject non-global addresses, including
shared address space (`100.64.0.0/10`), on initial requests and redirects.
Cancelling a persistent-shell command signals its live process group, reaps the
shell and closes its pipes before the next call, which starts with fresh state.
A per-call `cwd` also accepts trailing shell comments without losing the session's
state. Incomplete cleanup is retried
before reuse. After confirmed shell exit, retained pipes are closed after the
drain deadline. Process groups are signaled only while the shell has no recorded
exit status.
Cancelling a stateless local command attempts process-group cleanup and settles
its pipe readers before returning cancellation. If process cleanup fails, the
original cancellation retains that failure as its cause. These checks remain
guardrails, not confinement.

!!! warning
    For native runs, don't combine `--mode readonly` with a more permissive `--permission-mode`
    and still call the result read-only.

Path checks inspect literal arguments. Shell wildcards, indirection, and broad
commands can return content from paths that weren't named. Use a read-only
mount, a minimal copy of the workspace, or a container when that matters.

### Read-only mode limits

Native `--mode readonly` and the `readonly` permission mode are guardrails with
known gaps today:

- **MCP tools.** MCP tools are added to every profile and aren't treated as
  writes, so a write-capable MCP tool still runs.
- **Environment variables.** `env` and `printenv` count as inspection
  commands, so environment variables, including API keys, can reach the model.

Subagents are not a gap: a subagent can't do more than the run that started
it. Every call it makes must pass both its own profile's rules and its
parent's effective permissions (including `--permission-mode`, the dashboard's
`--max-permission` ceiling and any ancestor's rules); the stricter decision
wins, and an approval is asked once through the parent. A subagent also uses
only tools its parent already has: it never opens its own MCP connections.

When nothing may change, use `--agent explore` with an empty `--mcp-config`,
add [`--no-edits`](#no-edits-runs-a-guardrail-not-confinement) so Garuda checks
the workspace afterwards, or work on a disposable copy of the project.

## Trusted configuration and executable extensions

A repository may provide profiles, skills, project instructions, and MCP
configuration under `.agent/`. It may **not** authorize its own Python tools or
hooks, because enabling either runs repository code:

```yaml
# ~/.agent/settings.yaml
trust_project_hooks: true
load_project_tools: true
```

Three more limits apply without any setting:

- **Profile permissions.** A profile inside the project may not set a
  `permission_mode` above the user's ceiling (`smart` unless you raise it):

  ```yaml
  # ~/.agent/settings.yaml
  agents:
    project_ceiling: smart   # readonly | smart | auto | yolo
  ```

  An explicit `--permission-mode` is your choice and is used as given.
- **Project MCP servers.** A server defined by the project's own config starts
  only after `garuda mcp trust` records your trust in that exact entry for that
  repository. Changing the entry, a script it runs, or a symlink it uses asks
  again. The grant selects configuration; it doesn't prove what the server does.
- **Project `garuda.yaml`.** Its `checks` and any model it names for the
  `native` harness are ignored (`config.project_untrusted`) until
  `garuda config trust` records your trust in those exact bytes. Any edit
  needs trust again, and a headless run can never create trust.

Before enabling a cloned project, review `.agent/tools/`, hook commands, agent
permissions, project MCP server commands, `garuda.yaml` checks, and root
`AGENTS.md` or `GARUDA.md`.

Trusted global settings own runtime launch commands and routing policy. Project
settings can refer to approved runtime IDs but can't define executable runtime
commands.

## The browser tool drives your real browser

The optional `browser` tool (native agents only) talks to a local browser
bridge such as Kimi WebBridge. The bridge controls **your own browser, signed in
to your accounts**. Anything the agent does there, it does as you: it can read
your mail, post, buy or delete. Pages are untrusted input, and a page can try
to instruct the agent. Treat turning it on like handing over your logged-in
laptop.

- **Off by default.** Only the global settings file can turn it on (see
  [the `browser` setting](../reference/configuration.md#browser-in-settingsyaml)),
  and only an agent whose `tools` list names `browser` gets it. A project's
  settings can't turn it on or change the address.
- **Loopback only.** The bridge address must be `127.0.0.1`, `::1` or
  `localhost`. Garuda talks to it without proxies or redirects.
- **Read and act actions.** `navigate`, `read_page`, `snapshot`, `find`,
  `wait`, `screenshot`, `list_tabs` and `scroll` only read. `scroll` is a fixed
  snippet Garuda owns, not page code from the model. `click`, `fill`,
  `send_keys`, `evaluate`, `upload`, `cdp` and `network` act. Any other action
  is refused.

| Permission mode | Read actions | Act actions |
|---|---|---|
| `readonly` | allowed | denied, even with a tool rule |
| `smart` | allowed | ask; with nobody to approve (`garuda run`, flows) that is a refusal |
| `auto`, `yolo` | allowed | allowed |

- **Tool rules.** In an agent definition, `permissions.rules.tools` takes
  `browser: allow|ask|deny` for every action and `browser:<action>` for one
  action, which wins over `browser`. For example `browser:click: allow` lets a
  `smart` agent click without asking, and `browser:evaluate: deny` refuses page
  JavaScript even under `yolo`. A misspelt action refuses the definition.
- **No-edits and readonly steps** get the read actions only. Read actions don't
  write the workspace.
- **Screenshots** go to a new private directory under the system temp
  directory (`garuda-browser-*`, mode 0700), never to the workspace or a path
  the model chooses. The result names the file. Garuda leaves the files there,
  and they may show private pages, so delete them when you are done.
  The bridge writes the file, so the path is on the bridge's machine. If Garuda
  runs on another host and reaches the bridge through a reverse SSH tunnel, the
  returned path does not exist on Garuda's host.
- **Uploads** take files inside the workspace only, and `path_rules` screen them
  as reads.
- **Sessions.** Each Garuda session uses its own bridge session,
  `garuda-<session id>`. The first page a run opens is always a new tab, so the
  agent never takes over the tab you are using. When the run ends, Garuda
  cleans up each bridge session it used. If the bridge reports tab-lifecycle
  support (`capabilities.tab_lifecycle` in `/status`) and gave a `workId`,
  Garuda calls `finish_browser_work`, which closes the tabs the run opened and
  keeps borrowed and handoff tabs. Otherwise it calls `close_session`. Neither
  closes a tab the agent did not open. Cleanup is best effort, with a short
  timeout, and never fails the run.
- **Results** are cut to `browser.max_output_bytes`, and secrets, cookies and
  authorization headers are redacted like other tool output.
- **Errors** are typed: `browser.daemon_unreachable` (the daemon isn't
  running), `browser.extension_disconnected` (the browser extension isn't
  connected), `browser.bridge_error` (the bridge refused the command),
  `browser.timeout`, `browser.bad_reply` (something else answers on that
  address) and `browser.invalid_arguments`.

## Dashboard and external runtimes

The dashboard binds to loopback, uses a capability token, and picks workspaces
from a server-side allowlist. Start it history-only when that's all you need:

```bash
garuda web --read-only
```

For live conversations, repeat `--allow-workspace` for each allowed directory
and set `--max-permission` as the browser's ceiling. A browser request can ask
for that posture or a stricter one, never a looser one. Subagents started by
that run stay within the same ceiling. See the dashboard's
[safety model](web-dashboard.md#safety-model).

ACP runtimes are different from native workspace execution. Garuda launches the
user-authenticated harness and records approvals, session state, leases, and
workspace evidence. It does **not** enforce native tool permissions or
completion checks inside that harness, which edits and runs commands with its
own authority. Read [External harnesses](external-harnesses.md) before using
one with untrusted code.

## Pre-run checklist

- [ ] Select the smallest workspace that does the job.
- [ ] Check existing Git changes, and secrets, in that workspace.
- [ ] Decide whether host execution is acceptable; otherwise choose Docker.
- [ ] Decide whether workspace commands need network access.
- [ ] Start with `readonly` or `smart`, not a permissive override.
- [ ] Review project hooks, Python tools, MCP commands, and instructions. For an
      untrusted repository, pass an empty `--mcp-config`.
- [ ] Confirm the native or ACP runtime and its credential boundary.
- [ ] Add `--check COMMAND` (or trusted project checks) so the result is
      verified by a command you chose, or `--no-edits` when nothing may change.
- [ ] Afterwards, inspect the session (`garuda sessions show latest`), workspace
      changes, and verification status.

## No-edits runs (a guardrail, not confinement)

`garuda run --no-edits` and a role's `write_policy: no-edits` impose read-only
permissions. Native runs screen tool requests. ACP runs use the Docker
confinement and approval policy below.

The no-edits check can also catch changes from other processes. Once the
run and everything it started have exited, Garuda compares the workspace
with a manifest taken before: every file, ignored ones included, with its
mode, symlink target and change time, plus the repository's refs, `HEAD`,
hooks, config and staged entries. If anything differs, or the comparison
could not be completed, the run reports **changes detected**, withholds its
output, exits with status 3, and records which paths changed. Nothing is
reverted: the changes stay for you to inspect. Only a complete, identical
comparison reports **no changes detected**.

## What a role's allow-list allows

A role's `approvals.allow` (see
[Commands a flow step may run without you](configuration.md#commands-a-flow-step-may-run-without-you)
and [`roles`](../reference/configuration.md#roles))
lets an unattended flow step run matching shell commands without anyone
answering. It is opt-in, set in your user `garuda.yaml` only (a project may
only remove patterns), and used only by flow steps that may edit.

What it does not do:

- It never allows an edit, delete, move, fetch or any request other than a
  shell command, nor a command that runs outside the step's workspace.
- It never allows a command with shell control or expansion characters
  (`;` `&` `|` `` ` `` `$` `>` `<` `\`, line breaks), whatever the patterns.
- It never applies to a no-edits step, a read-only (Docker-confined) role,
  `garuda run` or the SDK.

What it does allow: exactly what you wrote, with your user's rights and no
confinement. A test runner runs code from the workspace — the tests, a
`conftest.py`, `package.json` scripts — and the agent may have written that
code during the step, so allowing `python -m pytest*` or `npm test` lets the
agent run code of its choosing through that command. Use it in workspaces you
would let the agent run code in anyway, keep patterns narrow, and prefer
`isolation: worktree` for long unattended flows. Every allowed command is
recorded with the pattern that matched, so `sessions show` and the session's
`approval:*` records show what ran this way.

## Read-only external harnesses run in Docker

For an external harness, any of `--mode readonly`, `--permission-mode readonly`,
`--no-edits`, role `permissions: readonly` or role `write_policy: no-edits`
requires Docker confinement. The strictest setting wins, including for bare
`--runtime` runs, continuations and queued runs. Garuda proves the boundary
before the harness starts:

- your workspace is mounted read-only, and writing into it or its `.git`
  fails;
- a bounded scratch directory is writable;
- the container user is not root and has no capabilities;
- no Docker socket, home directory, credential store or other workspace is
  mounted.

The harness inside the image must be one you installed and logged in to
there yourself; Garuda passes no host credential in. Name the image in your
user `garuda.yaml` (every key: [`harnesses`](../reference/configuration.md#harnesses)):

```yaml
harnesses:
  claude:
    confinement:
      image: my-claude-acp:latest
      command: [claude-agent-acp]   # optional; the manifest's command otherwise
      mounts: [/opt/tools]          # optional; absolute host paths, mounted read-only
```

Without a configured image, without Docker, or if the proof fails, the run
refuses with `workspace.readonly_unenforced`. The image setting is user-only.
Build or pull the image yourself: the proof never pulls it. The container runs
as you (your uid and gid, never root; uid 65534 only when Garuda itself runs as
root) with `HOME=/scratch`, so it can read a private (`0700`) workspace, and
the proof refuses a workspace the container cannot list. Every mount is
read-only, so running as you grants no write. It does let the harness read
every workspace file you can read, including owner-only ones, so keep secrets
out of a workspace you review this way. A `mounts` entry may
not be your home directory, a hidden directory in it (a possible credential
store), the Docker socket, or a path that overlaps the workspace.

Once confinement is proven, Garuda approves ACP requests of kind `execute`,
`read`, `search` and `fetch` when the harness offers a one-time approval.
It denies `edit`, `delete`, `move` and every other kind, including missing
kinds. The read-only bind mount enforces workspace protection. The approval
policy adds defense in depth. Garuda keeps the harness mode selected for the
run and records the kind, outcome and reason in the session and trace. The
host readonly approval policy remains deny-all.

The no-edits manifest also follows a linked checkout's resolved Git
administrative and common directories. It checks the active HEAD and staged
entries plus shared refs, hooks and configuration. An unresolved Git pointer
means attribution is unknown; it cannot report an unchanged workspace.

## Next steps

- [Change code safely](../use-cases/change-code.md#run-untrusted-code-in-docker): Docker and OS-sandbox runs, step by step.
- [External harnesses](external-harnesses.md): what Garuda does and does not control inside Claude Code, Codex and other harnesses.
- [Sessions and flows](sessions-and-flows.md#worktree-sessions): worktree sessions, checked merges and flow checkpoints.
- [Configuration](configuration.md#permissions-and-hooks): permission rules and hooks in settings.
