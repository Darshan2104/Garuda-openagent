# Dynamic workflows: the orchestrate step

Define a team of agents, give them a task, and let a lead agent decide who does what.

<p class="gd-facts" markdown>Before you start: a Git checkout, and at least one
[harness logged in](subscriptions.md) · one switch
in your user `settings.yaml` · a run costs several times a single agent
([Cost](#cost))</p>

New to this? [Build a dynamic workflow](../use-cases/dynamic-workflow.md) is a
15-minute tutorial that ends with a working team.

## What it is

A normal flow is a fixed list of steps that you write. In an **orchestrate
step** you only list the **agents** and give the task. A **lead** agent then
decides, turn by turn:

- how to split the task into smaller tasks;
- which agent does each task;
- when to call an agent back with a narrower task;
- when the work is done.

The lead and each agent are [roles](roles.md), so each can run on any harness
with any model: the lead on Claude Code with Opus, one agent on Pi, another on
Codex. Every session works in its own copy of your project. Garuda collects the
accepted changes and writes them to your workspace **once, at the end, all or
nothing**.

### When a static flow is better

Use a normal flow ([Defining a flow](defining-flows.md)) or a single
`garuda run` when:

- **The work fits in one agent session.** Use a single `garuda run`, even when the
  work splits into independent files.
- **The work is sequential.** If each part depends on the one before, splitting
  it only adds hand-offs.
- **Cost matters.** A team costs about 3 to 10 times one agent ([Cost](#cost)).
- **You already know the steps.** If you can write "plan, build, review", a
  [packaged flow](starters.md#packaged-flows) is cheaper and easier to predict.

An orchestrate step pays off when the task splits into **independent parts on
different files**, such as a feature, its tests and its docs, and each part is large
enough to outweigh the lead's own turns.

## Quick start

The packaged [`orchestrate`](starters.md#orchestrate) flow has a lead, three
agents and a reviewer. This example runs all of them on Claude Code.

<div class="gd-steps" markdown>

1.  **Turn the switch on**

    Add this to your **user-level** settings file. A project's `settings.yaml`
    cannot turn it on.

    ```yaml title="~/.agent/settings.yaml"
    flows:
      orchestrate: true
    ```

2.  **Create the roles**

    ```bash
    garuda init --flows orchestrate --model claude=sonnet --model claude=opus
    ```

    `init` shows the file it proposes and asks before it writes
    `~/.agent/garuda.yaml`. If you already have one, it keeps a backup and
    replaces it. The second model is the reviewer's: a reviewer must differ from
    the agents it reviews.

    The agents run as the `coder` role. Let them run your tests: nobody answers
    their requests during the step, so a command you do not allow is denied.

    ```yaml title="~/.agent/garuda.yaml (add the approvals lines)"
      coder:
        harness: claude
        model_id: sonnet
        approvals:
          allow: ["python -m pytest*"]     # your test command
    ```

3.  **Run it in a Git repository**

    ```bash
    garuda flow run orchestrate -t "Add a --json flag to export, with tests and docs"
    garuda flow show latest
    ```

    `flow run` prints the lead's summary, and the changes are in your workspace,
    not committed. `flow show` prints a table of every task: its agent, harness and
    model, status and changed files.

</div>

## Write your own team

The agents are yours to choose. Each is a name, a role and a prompt that tells
the lead what the agent is for:

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  boss:   {harness: claude, model_id: opus,   permissions: smart}
  coder:  {harness: claude, model_id: sonnet, permissions: auto}
  tester: {harness: claude, model_id: sonnet, permissions: auto}
flows:
  solve:
    description: A lead splits the task across a coder and a tester.
    limits: {silence_min: 30}   # stop a session that is silent for 30 minutes
    steps:
      - id: solve
        orchestrate:
          lead: boss
          agents:
            coder:  "Writes and changes code. Touch only the files you are given."
            tester: "Writes tests and runs them. Report failures with the output."
```

```bash
garuda config check
garuda flow run solve -t "Add rate limiting to the public API"
```

`config check` prints the advice `advice.edit_unchecked`, because nothing reviews
this step's changes. It does not block the run. To add a reviewer or a test
command, see
[Review or check an orchestrate step](defining-flows.md#review-or-check-an-orchestrate-step).

## How one run works

```mermaid
sequenceDiagram
    participant L as Lead
    participant G as Garuda
    participant A as Agents
    G->>L: the task and the list of agents
    L-->>G: tasks
    G->>A: one task each, in separate copies
    A-->>G: notes and changed files
    Note over G: check paths,<br/>collect accepted changes
    G->>L: results of every task, the latest diff
    L-->>G: more tasks, or a summary
    Note over G: on a summary,<br/>apply everything once
```

1. **Lead turn.** A new session of the lead starts in a **throwaway copy** of the
   work so far. It can read the code and, if its role allows, run the tests.
   Changes it makes there are thrown away. It replies with tasks, or with a
   summary when the work is done.
2. **Agents work.** The round's tasks run at the same time, each in its own copy
   with its own role's harness, model and permissions. Each agent ends with notes:
   what it did, what it changed, how it checked it and what is still open.
3. **Garuda checks each task.** A change outside the task's `paths` fails the task,
   and so does any change in a read-only task (`paths: []`). A failed task's
   changes are dropped, the lead is told why, and the run goes on. Files Git does
   not track in `__pycache__`, `.pytest_cache`, `.mypy_cache` and `.ruff_cache`
   folders are neither counted nor applied.
4. **Next lead turn.** The lead sees the status of every task, the latest notes
   and a diff of the last round. It sends more tasks or a summary.
5. **Finish.** On a summary, Garuda writes all accepted changes to your workspace,
   and the flow goes on to its next step.

### Rounds and the integration copy

Each round builds on the accepted work of earlier rounds. Garuda keeps that work
in an **integration copy** and touches your workspace only at the end:

```mermaid
flowchart TD
  ws[("Your workspace")] -->|copied at the start| integ["Integration copy"]
  integ -->|one copy per task| tasks["Tasks of a round"]
  tasks -->|accepted changes| integ
  integ -->|"on a summary, applied once"| done[("Your workspace,<br/>changed")]
```

- **Leave the workspace alone while the step runs.** If anything in it changes,
  Garuda applies nothing. For a long run, use `isolation: worktree` on the flow,
  so it works in its own checkout.
- **Files that Git ignores are not copied**: installed dependencies, build output,
  `.env`. Tests that need them may not run in a copy.
- After `max_rounds` rounds the lead gets one last turn, for the summary only. If
  it still gives no usable one, Garuda applies the accepted work and writes the
  summary itself, with a warning.
- If every task fails in two rounds in a row, the step stops.

After a usage limit or a failure, `garuda flow resume FLOW_ID` keeps the finished
rounds and tasks. See
[Resuming an orchestrate step](recovery.md#resuming-an-orchestrate-step).

## Example: three harnesses in one team

The lead runs on Claude Code with Opus. The agents run on Pi, on Codex and on
Claude Code with Sonnet. A second Codex model reviews the result.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  boss:
    harness: claude
    model_id: opus
    permissions: smart
    approvals:
      allow: ["python -m pytest*"]     # the lead may run the tests in its copy
  coder:
    harness: pi
    permissions: yolo                  # Pi runs only under yolo; it takes no model_id
  tester:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: auto
    approvals:
      allow: ["python -m pytest*"]
  writer:
    harness: claude
    model_id: sonnet
    permissions: auto
  reviewer:
    harness: codex
    model_id: gpt-5.6-sol              # not a model the lead or an agent uses
    permissions: readonly
harnesses:
  claude: {max_parallel: 2}
  codex: {readonly_without_docker: copy}   # lets the reviewer run without Docker
flows:
  mixed-team:
    description: A Claude lead splits the work across Pi, Codex and Claude agents.
    isolation: worktree                # work in a separate checkout
    limits: {silence_min: 30}          # stop a session that is silent for 30 minutes
    steps:
      - id: solve
        orchestrate:
          lead: boss
          agents:
            coder:  "Writes and changes code. Touch only the files you are given."
            tester: "Writes tests and runs them. Report failures with the output."
            docs:   {role: writer, prompt: "Updates the README and docs for the change."}
          max_rounds: 3
          max_parallel: 3
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, inputs: [summary], outputs: [review]}
```

```bash
garuda config check --probe      # are the harnesses and models available?
garuda flow run mixed-team -t "Add rate limiting to the public API"
garuda flow show latest
```

- **Pi** picks its model in Pi's own settings: Garuda refuses `model_id` for it
  (`role.options_unproven`). `yolo` approves everything Pi asks for
  ([What each harness supports](subscriptions.md#what-each-harness-supports)).
- **The result is in the flow's own worktree**, because of `isolation: worktree`.
  `garuda flow run` prints how to merge it.
- This configuration is tested to load and to pass every check before the first
  session. It has not been run with the real models yet.

## Configuration

An orchestrate step has the key `orchestrate` in place of `role`:

| Key | Default | Allowed | Meaning |
|---|---|---|---|
| `lead` | required | a role name | Plans, hands out tasks and writes the summary |
| `agents` | required | 1 to 16 | The agents the lead may give tasks to |
| `max_rounds` | 3 | 1 to 5 | Rounds of tasks |
| `max_parallel` | 3 | 1 to 6 | Tasks per round, run at once |

Write an agent as `NAME: PROMPT`, where the name is also the role, or as a
mapping:

```yaml
agents:
  coder: "Writes and changes code."
  docs:
    role: writer                             # default: the agent's name
    prompt: "Updates the README and docs for the change."
    web: true                                # may search and fetch public web pages
```

Two agents may share a role with different prompts.

- **Sessions.** One attempt may use at most 30 sessions, or the configuration is
  refused. With `max_rounds: 4`, `max_parallel` can be at most 5; with
  `max_rounds: 5`, at most 3. The defaults use at most 17.
- **Limits.** The step's `limits` apply to each session on its own. Without one, a
  silent harness session is never stopped, so set `silence_min` or turn on
  [protections](defining-flows.md#protections-flowsprotections).
- **Approvals.** Nobody answers an agent's requests during the step. What its
  role's permissions and `approvals.allow` do not cover is denied. Allow the
  commands your agents need, such as your test command. Garuda tells each session its
  role's list, and to run a command without pipes, redirects or chaining.

Every key is in the [Configuration reference](../reference/configuration.md#flows).

### Native and read-only roles

- **Native roles** (`harness: native`) can lead and be agents
  ([what differs](../reference/configuration.md#native-loop-roles-in-an-orchestrate-step)).
- **Read-only roles** can lead, and can take tasks that change no file. On an
  external harness they need a [Docker image](roles.md#read-only-roles-run-in-docker),
  or, on Claude Code and Codex only, `readonly_without_docker: copy`
  ([details](../reference/configuration.md#read-only-roles-in-an-orchestrate-step)).
  In checked and dashboard runs an external one needs the Docker image.
- **A read-only lead cannot run tests.** Give them to an agent that can.

You rarely need a read-only agent: the lead can give any agent a task with
`paths: []`, which fails if it changes a file.

## Where it runs

| How you start it | Does it run? |
|---|---|
| `garuda flow run NAME` | Yes |
| `garuda flow run NAME --check "…"`, or with `checks:` configured (Linux) | Yes, with the exceptions below |
| **Start flow** in the [dashboard](../guides/web-dashboard.md#flows) (Linux) | Yes, with the exceptions below |
| A queued background run | No |
| [Automatic quota recovery](recovery.md#automatic-quota-recovery) | No: resume the flow yourself after the limit resets |

Checked and dashboard runs refuse the step when the lead or an agent is read-only on an
external harness without a [Docker image](roles.md#read-only-roles-run-in-docker)
(`readonly_without_docker: copy` does not count there), or when
`approvals.confined_copies` is on. Every refusal is
`flow.orchestrate_unsupported`, before any session starts.

To watch a run in the dashboard, however you started it, open the flow from
**Activity**. Its [Picture](../guides/web-dashboard.md#the-flow-picture) tab shows the
lead's tasks as they run, and the **Orchestrated tasks** card shows the lead's plan,
every task by round and the lead's summary.

## Limits to know about

- **A copy is not a sandbox.** Sessions run on your machine with your user's
  access. A native agent's `bash`, `grep`, `glob` and `ls` can reach files outside its
  copy, and so can an external harness if its permissions allow it.
- **A stray write to your workspace stops the final apply.** Garuda compares the
  workspace before and after. If it changed, none of the step's work is applied, and
  the stray write is not undone. A write elsewhere on your
  machine is not detected.
- **Native read-only is a set of permission rules, not a sandbox.** The rules cover
  Garuda's own tools. MCP tools and a project's own tools can still write.
- **No live chat between agents.** An agent cannot message another one, and the lead
  cannot steer an agent while it works. The lead passes notes on between rounds.
- **A Git repository is required**, without submodules, sparse checkout or Git LFS.
- **No agent can change** `.gitignore`, `.gitattributes`, `.gitmodules` or a symlink.
- **Not in every flow.** A flow with `on_result` routes needs a check step to hold an
  orchestrate step, and no route may lead back to it.

## Cost

Every session starts with the harness's own context: about **22,000 tokens**
before any work.

| Run | Sessions | Tokens before any work |
|---|---|---|
| One agent (`garuda run`) | 1 | about 22,000 |
| 3 rounds of 3 tasks, with 4 lead turns | 13 | about 290,000 |
| The most one attempt may use | 30 | about 660,000 |

A requested change in a [review](defining-flows.md#review-or-check-an-orchestrate-step)
runs the whole step again. A reviewer on a stronger model than the agents can be about
half of the bill. To spend less:

- lower `max_rounds` and `max_parallel`;
- give simple work to agents on a cheaper model;
- list only the agents the task needs.

## The lead's reply

You do not write these blocks: Garuda tells the lead how. They help when you read a
session or debug a lead that gets them wrong.

The lead ends each turn with a `tasks` block or a `summary` block. It may add a
`plan` block, which Garuda gives back to it on the next turn. A first turn:

```text
<garuda-artifact type="plan">
1. Find every public route. 2. Add a limiter module. 3. Wire it in and test it.
</garuda-artifact>
<garuda-artifact type="tasks">
[{"id": "routes", "agent": "scout", "task": "List every public route under api/ with file:line.",
  "paths": [], "inputs": []},
 {"id": "limiter", "agent": "coder", "task": "Add a token-bucket rate limiter in api/limits.py with a limit(key) function.",
  "paths": ["api/limits.py"], "inputs": []}]
</garuda-artifact>
```

The next turn calls the coder back and passes on earlier notes:

```text
<garuda-artifact type="tasks">
[{"id": "wire", "agent": "coder", "task": "Call limit() at the start of each route listed in the notes.",
  "paths": ["api/routes"], "inputs": ["r1-routes", "r1-limiter"]},
 {"id": "tests", "agent": "tester", "task": "Write tests for api/limits.py and run them.",
  "paths": ["tests/test_limits.py"], "inputs": ["r1-limiter"]}]
</garuda-artifact>
```

The last turn:

```text
<garuda-artifact type="summary">
Added a token-bucket limiter (api/limits.py) and wired it into every public route.
Tests in tests/test_limits.py pass.
</garuda-artifact>
```

| Key of a task | What it says |
|---|---|
| `id` | A short name. Garuda adds the round: `wire` in round 2 becomes `r2-wire` |
| `agent` | A name from `agents` |
| `task` | What to do, in up to 2,000 characters. The agent sees your task and this text, not the lead's plan |
| `paths` | Up to 16 files or folders the task may change; `[]` for none. Two tasks of one round may not share a path |
| `inputs` | Up to 6 finished tasks of earlier rounds whose notes the agent gets |

All five keys are required. A reply Garuda cannot use gets one retry in a new lead
session that is told what was wrong. A native lead calls the tools `submit_tasks`
and `submit_summary` instead of writing blocks. The first call Garuda accepts is
final and ends the lead's turn; a refused one is corrected in the same session.

## Troubleshooting

Start with `garuda flow show latest`: it says why each task failed.

| Code | What to do first |
|---|---|
| `config.orchestrate_disabled`, `flow.orchestrate_disabled` | Turn the [switch](#quick-start) on |
| `flow.orchestrate_unsupported` | Run it from a terminal without `--check`, or give a read-only role's harness a Docker image ([Where it runs](#where-it-runs)) |
| `flow.orchestrate_role_unsupported` | Remove `web: true` from a native or read-only agent |
| `workspace.readonly_unenforced` | Give the read-only role an image or `readonly_without_docker: copy`. In a checked or dashboard run: start Docker and have the image on this host, then resume |
| `flow.review_not_independent` | Give the reviewer another model than the lead and every agent |
| `flow.delegate_workspace_unsupported` | Run it in a plain Git repository |
| `flow.tasks_invalid`, `flow.output_missing` | The lead gave no usable reply, even after its retry: use a stronger model, then resume |
| `flow.orchestrate_session_refused` | A native role could not start: fix its MCP server or model setting |
| `flow.orchestrate_stalled` | Every task failed twice in a row: fix the cause, then resume |
| `flow.orchestrate_lead_no_summary` | A warning: the work is applied and Garuda wrote the summary |
| `flow.no_edits_changed` | The workspace changed during the step: inspect it with `git status` |
| `flow.step_failed` | A lead session failed, or the changes could not be applied: read the cause |
| `flow.quota_wait` | A Claude usage limit: resume after the reset |
| `flow.orchestrate_sessions_spent` | Too many resumes: start a new flow |
| `flow.delegate_combine_recorded`, `flow.quarantined` | Garuda may have started writing the changes: inspect the workspace, then start a new flow |

Each code is explained in full in
[Error and stop codes](../reference/troubleshooting.md#error-and-stop-codes).

## Next steps

<div class="grid cards" markdown>

-   :material-school: **Build a dynamic workflow**

    ---

    The tutorial: a small team, a practice project, and a reviewer.

    [:octicons-arrow-right-24: Start](../use-cases/dynamic-workflow.md)

-   :material-view-gallery: **Teams to copy**

    ---

    Three teams for real work, each with what it costs.

    [:octicons-arrow-right-24: Recipes](examples.md#dynamic-teams)

-   :material-account-group: **Roles**

    ---

    Pick the harness, model and permissions for the lead and each agent.

    [:octicons-arrow-right-24: Roles](roles.md)

-   :material-account-key: **Use your subscriptions**

    ---

    Connect Claude Code, Codex, Pi and the other harnesses.

    [:octicons-arrow-right-24: Connect them](subscriptions.md)

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    Follow a flow while it runs and read its record afterwards.

    [:octicons-arrow-right-24: Read](run-watch-resume.md)

</div>
