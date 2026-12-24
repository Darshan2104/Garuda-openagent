# Sessions

Look back at any run, continue it, branch from it, or run it in the background.

Every run is recorded as a **session**. It holds the run's metadata, event
log, conversation checkpoint and approvals in `~/.agent/sessions/<id>/` (set
`GARUDA_SESSIONS_DIR` to move the store).

## When to use it

- Look back at what a run did and whether its checks passed.
- Continue a conversation, or start a new one that knows what an earlier
  session did.
- Run a task in the background and keep your terminal.

## Quick example

<div class="gd-steps" markdown>

1.  **Name a run**

    ```bash
    garuda run --name fix-tests -t "Fix the failing tests"
    ```

2.  **Look at it**

    ```bash
    garuda sessions
    garuda sessions show fix-tests
    ```

    The first command lists this project's recent sessions. The second
    prints one in full.

3.  **Continue it**

    ```bash
    garuda run --resume fix-tests -t "Also add a regression test"
    ```

    The agent gets the conversation back, in a new session linked to the
    first.

</div>

Three ways to build on an earlier session:

```mermaid
flowchart LR
  s["Session<br/>fix-tests"]
  s -->|"--resume: whole conversation"| r["Linked session<br/>continues the work"]
  s -->|"--fork: messages up to a point"| f["New session<br/>tries another approach"]
  s -->|"@fix-tests or --with: brief only"| b["New session<br/>small context"]
  click r "#resume-a-conversation" "Resume a conversation"
  click f "#fork-from-an-earlier-point" "Fork from an earlier point"
  click b "#reuse-what-another-session-did-briefs" "Briefs"
```

## How to use it

### List and inspect

```bash
garuda sessions                 # this project's 20 most recent sessions
garuda sessions --limit 50      # more of them
garuda sessions show NAME       # everything about one session
garuda sessions --json          # the same data the dashboard serves
```

`garuda sessions show` prints state, outcome, verification, queue position,
branch, pending approvals, spend and lineage; add `--json` for scripts.

### What is recorded about a session

Four separate facts keep "it finished" apart from "it worked":

| Fact | Values | Answers |
|---|---|---|
| `process` | `starting`, `live`, `exited`, `missing`, `unknown` | Is its process still running? |
| `work` | `queued`, `working`, `waiting`, `done`, `stopped` | Where is the work? |
| `outcome` | `completed`, `failed`, `refused`, `cancelled` | How did it end? |
| `verification` | `passed`, `failed`, `unavailable`, `invalidated` | Did a check you trust pass? |

`garuda sessions` shows one word per session: the work state while active,
the outcome once ended, or **crashed** when the process is gone but the work
never ended. The agent's own completion check is recorded apart as
`self_check` ([Budgets and checks](budgets-and-checks.md#the-agents-own-self-check)).

Generated `current-task.md` and `handoff.md` files redact credential
assignments (`DB_PASSWORD=...`, `OPENAI_API_KEY: ...`, `sk-ant-` tokens and
similar) on a best-effort basis; keep secrets out of commands and output
anyway.

A native run that has ended also has `metered` in `--json`: its model calls,
total tokens and cost, and how many calls did not report them. With any such
calls, the totals are a lower bound. It is `null` when nothing was recorded.

### External harness sessions

For a run on an external harness (Claude Code, Codex and others),
`garuda sessions show` adds what the harness reported and met:

| Field (`--json`) | What it holds |
|---|---|
| `reported_usage` | Cost, model, context use and adapter version the harness adapter reported, the latest report per segment. Garuda did not meter it, so the session's own `usage` and `cost` stay unknown and no spend cap counts it |
| `step_reported_usage` | On a flow's own session: its step sessions' reported costs added up, with `cost_complete` and `models`. `null` on other sessions |
| `approval_summary` | Tool approval requests: `requested`, `allowed`, `denied`, `all_denied`, and `allow_listed` when a role's allow-list allowed any. Timed-out, disconnected and cancelled requests count as denied. `null` only for native runs |
| `acp_session` | What the agent offered at start: its identity, options with their default values, and modes. `acp_mode` is the permission mode that ran; `session_request` names the `cwd` and the MCP servers offered (never their commands or environment) |
| `adapter` | The harness, its catalog version, and the name and version the adapter reported. `agent_segment` and `agent_digest` name the role's agent definition |
| `initial_selection` | How the runtime was chosen ([Routing](../features/routing-and-handoff.md#the-classifier)) |
| `workspace_kind` | The workspace kind; a read-only run's container is recorded as `confinement` |
| `event_log` | Which logs exist: `native` (Garuda's event log) and `external` (the harness's trail). A flow's own session has neither; each step keeps its own |
| `error` | The code and message of a failed run, such as `role.option_missing` |

A run whose tool calls were all refused can still end `completed`.
`garuda run` then prints a warning such as `1 of 1 tool approval requests were
not allowed (every one was blocked)`; the exit status does not change. These
fields are recorded when the run starts, so a run that failed early still shows
them. For opt-in tool detail, see
[Study traces](../features/usage-and-limits.md#study-traces).

### Names and references

- `--name NAME` names a session, unique in the project. Without it Garuda
  makes one from the task.
- Anywhere a session is expected (`--resume`, `sessions show`, `approvals`)
  you can give a full id, a unique prefix, a name, or `latest` (this project's
  newest). Add `--all-projects` to `--resume latest` to search every project.
- A project is the nearest Git repository around the workspace (linked
  worktrees share their main repository's project), or the workspace itself.

### Resume a conversation

```bash
garuda run --resume latest -t "Now explain how errors are reported to the user"
```

`--resume S` continues `S` in a new, linked session (`resumed_from`); nothing
is overwritten. A native session gets its transcript and working state back,
with the current agent's instructions. A session whose process is still
running refuses (`session.live_owner`). `--resume S --as RUNTIME` continues on
another runtime from `S`'s brief.

### Reuse what another session did: briefs

```bash
garuda run --no-edits -t "In two sentences, explain what @fix-tests changed and why"
garuda run --with fix-tests --with add-docs -t "Write the release note for these changes"
```

`@name` in a task (or any `garuda chat` message), or `--with NAME`, attaches
that session's **brief**: its task, state, changed files, checks and final
answer, as labelled data. The transcript is never attached, which keeps the new
run's context small. A session from another project needs
`--with-id FULL_ID` and your permission: Garuda asks at a terminal, or pass
`--allow-cross-project-context` in a script.

### Fork from an earlier point

```bash
garuda sessions fork-preview SOURCE_SESSION --at 5 --json
garuda run --fork SOURCE_SESSION --fork-at 5 -t "Try the other approach"
```

A fork starts a new session from a saved native conversation, keeping messages
`0` through `--fork-at` (zero-based, inclusive, in the source's
`messages.json` checkpoint). If that point cuts a batch of tool calls, Garuda
backs up before the batch. It is a **context rewind only**: files and
processes are not restored, earlier check results are stale, and the fork must
verify its own work. `fork-preview` checks the source without running
anything. A fork refuses external-harness sources, live sources, `--resume`,
`--as`, `--bg` and worktree isolation.

### Run in the background

```bash
garuda run --bg --name docstrings -t "Add a one-line docstring to every function in src/calc/__init__.py"
garuda sessions show docstrings
garuda sessions cancel docstrings
```

`--bg` records the session as `queued`, prints its id on stdout and returns.
A detached worker waits in a first-in, first-out queue for a free slot, then
runs it; its output goes to `worker.log` in the session folder. Nobody answers
approvals, so an action that needs one is denied. `garuda sessions cancel`
removes a queued session, or stops the running worker once its recorded
process matches. Slots are limited per runtime with `capacity` in your global
settings ([Usage and limits](../features/usage-and-limits.md)).
`--bg` does not combine with `--resume`, `--fork` or `--trajectory`.

### Answer approvals from elsewhere

While an approval prompt waits in `garuda chat` or a dashboard conversation,
the request is also published to the session's `approvals/` folder:

```bash
garuda approvals list latest
garuda approvals answer latest APPROVAL_ID --allow
```

The first answer wins and is recorded once. An answer is bound to that exact
request: a replayed, edited, expired or late answer counts as a denial, and so
does a change in the permission ceiling after the request. Pass
`--digest DIGEST` from `approvals list` to refuse unless the request is the one
you reviewed. Headless runs deny at once and never wait.

### Worktree sessions

`--isolation worktree` gives a session its own Git worktree and branch;
`garuda sessions merge` checks and publishes its work, and
`garuda sessions remove-worktree` cleans up
([Workspaces](workspaces.md#git-worktrees)).

### When a session crashed

A crashed session keeps its workspace lease until Garuda can prove its
processes are gone. `garuda sessions show ID --json` shows the owner and what
it holds, and `garuda runtime recover --session ID` releases it
([Workspaces](workspaces.md#when-a-run-dies)).

## Examples

### Pick up yesterday's work

Use `latest` when you do not remember the name. It means this project's
newest session.

```bash
garuda sessions
garuda run --resume latest -t "The login test still fails on empty passwords. Fix that too" --check "python -m pytest -q"
```

### Write a release note from two finished sessions

Use briefs when a new run only needs to know what earlier sessions did, not
their whole transcripts.

```bash
garuda run --with fix-tests --with add-docs -t "Write the release note for these changes"
```

### Run a long task in the background

Use `--bg` to keep your terminal. Give the run a check, then look at the
result when it is done.

```bash
garuda run --bg --name docstrings -t "Add a one-line docstring to every function in src/calc/__init__.py" --check "python -m pytest -q"
garuda sessions
garuda sessions show docstrings
```

## In a workflow

Each flow step is its own session, and the flow has a session too; all of
this applies to them. Flows add their own resume and rollback commands. An
external harness session records the harness's trail instead of a native
transcript, and resumes from a brief. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "A fork does not restore files"
    `--fork` rewinds the conversation only. Files and processes are not
    restored, and earlier check results are stale.

!!! warning "A background run cannot ask you anything"
    Every action that needs approval is denied. Give the run rules that
    allow what it needs.

!!! note "Other limits"
    - Names, prefixes and `latest` are looked up in the current project; use
      a full id or `--all-projects` across projects.
    - `--resume` with a changed agent definition records both digests and
      leaves the earlier session as it was.

## Next steps

<div class="grid cards" markdown>

-   :material-cube-outline: **Workspaces and sandboxes**

    ---

    Give a session its own worktree, then check and merge it.

    [:octicons-arrow-right-24: Workspaces and sandboxes](workspaces.md)

-   :material-check-decagram: **Budgets and checks**

    ---

    What `verification` and `self_check` mean in a session.

    [:octicons-arrow-right-24: Budgets and acceptance checks](budgets-and-checks.md)

-   :material-layers-outline: **Context management**

    ---

    Why a brief keeps a new run's context small.

    [:octicons-arrow-right-24: Context management](context.md)

</div>

More: How it works: [How sessions are recorded and resumed](../how-it-works/sessions.md) ·
[CLI reference: sessions](../reference/cli.md#garuda-sessions) ·
[approvals](../reference/cli.md#garuda-approvals-answer) ·
Tutorials: [Name a session and build on it](../use-cases/change-code.md#name-a-session-and-build-on-it),
[Run a task in the background](../use-cases/parallel.md#run-a-task-in-the-background),
[Fork an earlier conversation context](../use-cases/advanced.md#fork-an-earlier-conversation-context)
