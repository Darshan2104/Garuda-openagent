# How Garuda works

The one-page mental model: who does the work, what the agent may do, where commands run, when work counts as done, and what gets recorded.

Garuda is the **runtime around a coding agent**. You give it a task. It decides
who does the work, where commands run, what the agent may do, when the work
counts as done, and it records everything in a session. Read this page before
the task guides, or come back to it when a term in another page is unclear.

## Quick example

One command, and the five decisions Garuda makes for it. Use this shape when
one agent should fix something and your tests should have the last word.

```bash
garuda run -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
```

| Step | What Garuda decides for this command |
|---|---|
| 1 · Runtime | No `--runtime` or `--role` is given, so the task goes to your `defaults.role` if you set one, else to the native harness (the rows below assume that) |
| 2 · Profile and permissions | The `build` profile, which may edit files; every tool call is screened by the permission mode |
| 3 · Workspace | The current directory, with commands run on your machine (`local`) |
| 4 · Completion | The `interactive` run mode's checks decide when the agent may stop |
| 5 · Session | The run is saved; then `python -m pytest -q` runs and sets the session's verification to `passed` or `failed` |

## Two parts: the harness and workflows

Garuda has two parts that you can use alone or together:

- The **harness** (the native harness: Garuda's own agent) runs one agent on
  one task: the model, its tools, what it may do, where its commands run,
  when its work counts as done, and the session that records it. `garuda run`
  and `garuda chat` use it. See the [Native harness](../harness/index.md)
  section.
- **Workflows** name roles in `garuda.yaml` (a harness such as Claude Code,
  Codex or the native harness, plus an exact model) and chain them into flows:
  plan, build, review, with checks and recovery. `garuda flow run` uses them.
  See the [Workflows](../workflows/index.md) section.

[Harness and workflows together](harness-and-workflows.md) shows how they
combine. The rest of this page follows one run from task to session record.
Click a step to jump to its explanation.

```mermaid
flowchart LR
  task(["Your task"]) --> runtime{"1 · Runtime<br/>who does the work"}
  runtime -- "each action" --> perm["2 · Profile and permissions<br/>screen each action"]
  perm -- "allowed" --> work["3 · Workspace<br/>runs the action"]
  work -- "agent says done" --> checks{"4 · Completion<br/>checks"}
  checks -- "not yet" --> perm
  checks -- accepted --> session[("5 · Session<br/>record")]
  click runtime "#1-runtime-who-does-the-work"
  click perm "#2-profile-and-permissions-what-the-agent-may-do"
  click work "#3-workspace-where-commands-run"
  click checks "#4-run-mode-when-work-counts-as-done"
  click session "#5-session-what-gets-recorded"
```

An external (ACP) harness replaces steps 2–4 with its own process and
authority. Garuda still records the session, but does not judge the result
itself; only a check you add verifies it.

## 1. Runtime: who does the work

| | Native (default) | External harness (ACP) |
|---|---|---|
| Who drives | Garuda's own model-and-tool loop | Claude Code, Codex, Cursor, OpenCode, Pi, Goose, or oh-my-pi |
| Credentials | An API key for your model provider, or a local model | Your own login to the vendor's CLI |
| Permission rules | Enforced by Garuda on every tool call | The harness acts with its own authority |
| "Done" means | Garuda's completion checks accepted the result | The harness ended its turn. Garuda does **not** verify it unless you add a check |
| Recorded | Messages, events, baseline, workspace delta, metrics | Normalized events, baseline, and workspace delta |

Pick one with `--runtime`, or run a `garuda.yaml` role with `--role` (its
harness and exact model). Without either, Garuda uses your `defaults.role` if
you set one, else `native` unless trusted routing rules choose otherwise. See
[External harnesses](external-harnesses.md).

**Verification is yours, not the agent's.** Passing the native completion
gate, or an ACP agent's own checks, is a *self-check*. A session is
*verified* only by an acceptance check you stand behind: a `checks:` entry in
your `garuda.yaml`, one in a project file you trusted, or `--check COMMAND`.
Garuda runs them after the session, records a receipt for each (who asked
for it, the exact command, the code it ran against, the result), and sets
verification to `passed` or `failed`. With none, verification is
`unavailable` (`verification.no_trusted_check`). A check that changes the code
it checks, or that depends on test infrastructure the session itself
changed (`conftest.py` for pytest, `package.json` for `npm test`), cannot pass.

## 2. Profile and permissions: what the agent may do

A **profile** bundles tools, permission rules, and a system prompt. Choose one
with `--agent`.

| Profile | Use it to… | Can edit files? |
|---|---|---|
| `build` (default) | implement changes and run commands | Yes |
| `plan` | analyse and produce a plan | No |
| `explore` | search and read a codebase quickly | No |
| `reviewer` | review code and report findings | No |
| `harbor` | run benchmarks inside an isolated container | Yes, unrestricted. Use only inside isolation |

Every tool call passes through the **permission mode**:

| Permission mode | Behavior |
|---|---|
| `smart` | Applies tool, path, and command rules. Refuses dangerous commands; asks for risky ones such as `sudo` or recursive `rm` |
| `readonly` | Allows inspection tools and side-effect-free shell commands; denies Garuda's write tools |
| `auto` | Allows every request; only per-tool `tool_rules` still apply (currently the same as `yolo`) |
| `yolo` | Allows every request; only per-tool `tool_rules` still apply. Use only inside a boundary you trust independently |

In a plain `garuda run`, nobody is there to answer an "ask", so it is denied
and recorded. `garuda chat` and the dashboard show you the prompt instead.
Background flow steps started from the dashboard, the ACP server and role
workers with external approvals **park** the ask instead: it waits until
someone answers it ([the dashboard's Approvals page](web-dashboard.md#approvals))
or until it times out and is denied
(default 300 seconds, set by `approvals.park_timeout_sec`).

A subagent started with `invoke_subagent` can never do more than its parent:
each call must pass both its own profile's rules and the parent's, and the
stricter decision wins. See [read-only limits](../harness/permissions.md#read-only-gaps).

## 3. Workspace: where commands run

`--workspace` picks the project directory. `--workspace-kind` picks how
commands are executed in it.

| Kind | Commands run… | Isolation |
|---|---|---|
| `local` (default) | on your machine, as you | None: permission rules are guardrails only |
| `tmux` | on your machine, in a visible tmux session | None |
| `sandbox` | under Bubblewrap (Linux) or Seatbelt (macOS) | Limits writes and network. On macOS it does **not** stop host file reads; on Linux it sees only the workspace, a fixed list of system folders read-only (`/usr`, `/etc`, `/opt` and similar) and scratch paths such as `/tmp` |
| `docker` | in a local container, project at `/workspace` | Yes, for workspace commands. The documented boundary for untrusted code |
| `remote` | in a container on another Docker host | Docker boundary on that host |

!!! warning "Some things always run on the host"
    The workspace kind governs the agent's commands. Garuda itself, model calls,
    MCP servers, `web_fetch` and `web_search`, and any project tools or hooks you
    enabled still run on the host, outside the workspace.

## 4. Run mode: when work counts as done

The run mode chooses which checks apply before native Garuda accepts completion.
Interactive and readonly runs can accept a summary without verification evidence.
That approval records `self_check: passed` only when this completion attempt
includes at least one verification command that the gate ran and examined and
that could fail if the work were wrong: one that runs a program, build or test
(execution) or asserts on a result (assertion). Commands that only display or list
content, such as `cat`, `ls` or `head`, and syntax-only checks are recorded as
evidence but leave the self-check at `no_evidence`. Tool results, workspace
changes, earlier attempts, and claims in the summary do not count as verification
evidence either. Completion and exit status are unchanged; independent verification
remains separate.

Outside readonly mode the gate also refuses one pattern outright: verification
made only of display or listing commands, offered when the last execution or
assertion command the run executed failed. "The compile failed, then I printed the
file" is rejected with a request to make that check pass and include it. A task
that only asks for the failure to be reported can still finish by calling
`task_complete` without verification commands, which records `no_evidence`.

| `--mode` | Checks | Extra model cost |
|---|---|---|
| `interactive` (default) | Local structural checks; evidence-free approval is labelled `no_evidence` | None |
| `readonly` | Same as interactive, with permissions forced read-only | None |
| `eval` | Acceptance criteria, LLM judge, and discriminating, stable evidence | About two calls per completion attempt |
| `rigorous` | Eval checks plus a plan → execute → critique → repair cycle | More than eval |

```mermaid
flowchart LR
  work["Agent works"] --> claim["Agent claims done"]
  claim --> check{"Checks for this mode"}
  check -- "missing evidence or failed check" --> work
  check -- pass --> accepted(["Result accepted"])
```

`standard` is an alias for `interactive`. An explicit `--permission-mode`
overrides the permissions a mode or profile would pick.

A verification command denied by policy still rejects that attempt, but its
unrun command set does not restrict later attempts. A command-free readonly
completion can therefore follow a denied check. Checks that actually fail still
constrain resubmission; eval and rigorous evidence requirements still apply.

Other refusals that leave commands unexamined also permit reusing them: unresolved
acceptance criteria, an empty or too-short summary, an unavailable workspace
baseline, an `answer_check` hook exception, or an LLM judge that cannot be reached
after retry or returns an unclear verdict. Commands may already have run when
the hook or judge fails. Each attempt still fails closed and counts as rejected;
an explicit judge `REJECTED` verdict still requires new evidence.

## 5. Session: what gets recorded

Each `garuda run` or `garuda chat` creates a session under
`~/.agent/sessions/<id>/` with metadata, the conversation, and an append-only
event log. Use it to:

- list runs with `garuda sessions`;
- continue one with `--resume latest` (this project's newest session), a name
  or an ID prefix: a native session gets its transcript back, an external
  harness's session continues from its brief;
- give a new session another session's brief with `--with NAME` or `@name`
  in the task — its task, state, changed files, checks and final output,
  never its transcript, attached as labelled data. Other projects' sessions
  need `--with-id` and your explicit grant;
- browse it with `garuda web --read-only`;
- export events with `--trajectory run.jsonl`.

Garuda also records the workspace's starting state, so the changes a session
made can be told apart from changes that were already there.

Four facts are kept apart for every session: whether its **process** is still
running, where its **work** is (`queued`, `working`, `waiting`, `done`,
`stopped`), its
**outcome** (`completed`, `failed`, `refused`, `cancelled`), and its
**verification** by a check you trust (`passed`, `failed`, `unavailable`).
`garuda sessions show NAME` prints them all. Sessions can also run in the
background (`--bg`) and in their own Git worktree (`--isolation worktree`);
see [Level 4](../use-cases/parallel.md).

## 6. Roles and flows: several agents on one task

--8<-- "docs/_snippets/flow-stepper.md"

```mermaid
flowchart LR
  task(["Your task"]) --> plan["plan<br/>planner"]
  plan -- "plan" --> build["build<br/>coder"]
  build -- "patch" --> review["review<br/>reviewer"]
  review -- "changes requested" --> build
  review -- "approved" --> checks{"Your checks"}
  checks -- "pass" --> done(["Verified"])
  click plan "../../workflows/roles/" "Roles"
  click build "../../workflows/defining-flows/" "Defining a flow"
  click review "../../workflows/defining-flows/#review-loops" "Review loops"
  click checks "../../workflows/checked-flows/" "Checked flows"
```

Once you use more than one model or harness, name **roles** in
`~/.agent/garuda.yaml`: which harness and exact model a `planner`, `coder` or
`reviewer` uses, with what permissions. A **flow** runs roles in order on one
task (for example plan → build → independent review), each as its own session,
passing only typed artifacts between them. Run one with
`garuda flow run NAME -t "…"`; a flow that stopped (a failed step, a usage
limit) continues where it stopped with `garuda flow resume FLOW_ID`
([how](../workflows/recovery.md#what-to-do-when-a-flow-stops)). A
role can also **consult** another role with one read-only question. See
[Level 5](../use-cases/teams.md) and the
[Workflows section](../workflows/index.md).

## Glossary

ACP
:   Agent Client Protocol. How Garuda launches and talks to external coding
    harnesses.

Agent definition
:   A versioned file that defines an agent: instructions, tools, permission
    rules and limits. Version 1 definitions `extend` a packaged agent. Manage
    them with `garuda agent ...`; see [Agent definitions](../harness/agent-definitions.md).

Artifact
:   A typed output (`plan`, `patch`, `review`, …) that one flow step hands to
    the next.

Brief
:   A short summary of a session (task, state, changed files, checks, final
    answer) that another run can attach with `@name` or `--with`.

Capacity
:   The most runs of one runtime allowed at once, set in `~/.agent/settings.yaml`.
    Background runs queue for a free slot.

Check
:   A command you trust (`--check`, or `checks:` in `garuda.yaml`) that Garuda
    runs after a session. Its result is the session's **verification**.

Collection model
:   An optional second, cheaper model that runs bounded, read-only
    investigation jobs for the main model. Off unless settings enable it and a
    collection model is bound.

Consult
:   One role asking another a question mid-task. The answer comes from a
    read-only session on a snapshot of the workspace.

Flow
:   Roles run in order on one task, each as its own session, with an optional
    independent review.

Handoff
:   Moving a saved native session to an external harness, as a reviewed,
    one-shot transaction.

Lease
:   Garuda's lock on a workspace, so two sessions can't make overlapping
    changes. Every editing session takes one: `garuda run`, `garuda chat`,
    dashboard chats, recipes, `serve` jobs, the SDK and runtime commands.

MCP
:   Model Context Protocol. Lets Garuda use tools from external MCP servers.

Native harness (native loop)
:   Garuda's own model-and-tool loop, which calls a model provider's API
    directly. It needs a provider API key or a local model.

Profile
:   The tools, permission rules and system prompt a native run uses, chosen
    with `--agent` (`build`, `plan`, `explore`, `reviewer`, `harbor`).

Recipe
:   A YAML file of steps, each run by an agent, with parameters.

Role
:   A name in `garuda.yaml` (`planner`, `coder`, …) for a harness, exact model,
    effort and permission ceiling. Run one with `--role`.

Self-check
:   The agent's own completion gate. Recorded apart from verification.

Skill
:   A `SKILL.md` file of instructions that the agent can load when relevant.

Trajectory
:   A JSONL export of a run's events, used for evaluation.

Worktree session
:   A session that edits its own linked Git worktree on a `garuda/<session>`
    branch, merged back with `garuda sessions merge`.

## Next steps

<div class="grid cards" markdown>

-   :material-download: **Install and first run**

    ---

    Put the model into practice: install, connect a model, run a task.

    [:octicons-arrow-right-24: Install](getting-started.md)

-   :material-account-group: **Your first flow**

    ---

    Roles and a plan → build → review flow, line by line.

    [:octicons-arrow-right-24: Your first flow](../workflows/first-flow.md)

-   :material-robot: **Native harness**

    ---

    Every part of a single run, page by page.

    [:octicons-arrow-right-24: Native harness](../harness/index.md)

-   :material-shield-check: **Permissions and workspaces**

    ---

    What each permission mode and workspace kind does and does not protect.

    [:octicons-arrow-right-24: Permissions](../harness/permissions.md) ·
    [Workspaces and sandboxes](../harness/workspaces.md)

</div>

More: [Workflows](../workflows/index.md) covers roles, flows, checks and
recovery, and [Harness and workflows together](harness-and-workflows.md)
shows how the two parts combine.
