# Dynamic workflows: the orchestrate step

Define a team of agents, give them a task, and let a lead agent decide who does what.

<p class="gd-facts" markdown>Before you start: a Git checkout, and at least one
[harness logged in](subscriptions.md) · one switch
in your user `settings.yaml` · a run costs several times a single agent
([Cost](#cost))</p>

## What it is

A normal flow is a fixed list of steps that you write. An **orchestrate step**
is different: you only list the **agents** and give the task. A **lead** agent
then decides, turn by turn:

- how to split the task into smaller tasks;
- which agent does each task;
- when to call an agent back with a narrower task;
- when the work is done.

Each agent is a [role](roles.md), so each can run on any harness with any
model: the lead on Claude Code with Opus, one agent on Pi, another on Codex,
another on Claude Code with Sonnet. Agents never edit your files directly:
each works in its own copy, and Garuda applies the accepted changes to your
workspace **once, at the end, all or nothing**.
<!-- verify after #1236 -->

### When a static flow is better

An orchestrate step is not always the right tool. Use a normal flow
([Defining a flow](defining-flows.md)) or a single `garuda run` when:

- **The work is sequential.** If each part depends on the one before, splitting
  it only adds hand-offs. Research on agent teams finds they do worse than one
  agent on sequential work.
- **Cost matters.** A team costs about 3 to 10 times one agent. Every session
  also starts with about 22,000 tokens of harness overhead before any work
  ([Cost](#cost)).
- **You already know the steps.** If you can write "plan, build, review", a
  [packaged flow](starters.md#packaged-flows) is cheaper and easier to predict.

It pays off when the task splits into **independent parts on different files**,
such as a feature, its tests and its docs, or several modules at once.

## Quick start

<div class="gd-steps" markdown>

1.  **Turn the switch on**

    Orchestrate steps are off by default. Turn them on in your **user-level**
    settings file. A project's `settings.yaml` cannot turn it on.

    ```yaml title="~/.agent/settings.yaml"
    flows:
      orchestrate: true
    ```

2.  **Define the roles and one flow**

    The lead and every agent are ordinary roles. Here all of them run on
    Claude Code, so one login is enough:

    ```yaml title="~/.agent/garuda.yaml"
    version: 1
    roles:
      boss:   {harness: claude, model_id: opus,   permissions: smart}
      coder:  {harness: claude, model_id: sonnet, permissions: auto}
      tester: {harness: claude, model_id: sonnet, permissions: auto}
    flows:
      solve:
        description: A lead splits the task across a coder and a tester.
        limits: {silence_min: 30}   # each session stops after 30 silent minutes
        steps:
          - id: solve
            orchestrate:
              lead: boss
              agents:
                coder:  "Writes and changes code. Touch only the files you are given."
                tester: "Writes tests and runs them. Report failures with the output."
    ```

    The agent names `coder` and `tester` are also their role names.

3.  **Check it and run it**

    ```bash
    garuda config check
    garuda flow run solve -t "Add rate limiting to the public API"
    garuda flow show latest
    ```

    `config check` prints an `[advice]` line (`advice.edit_unchecked`) because
    nothing reviews or checks the step's changes; advice never blocks a run
    ([Design advice](defining-flows.md#design-advice)). `flow run` prints the
    lead's final summary, and the changed files are in your workspace.
    <!-- verify after #1236 -->

</div>

!!! warning "Not runnable yet in this version"
    The configuration, the switch and every refusal are in place, but the run
    loop is still being built. A run stops when it reaches the step with
    `flow.orchestrate_unavailable`, before any session starts.
    <!-- verify after #1236: remove this note once the loop merges -->

## How one run works

```mermaid
sequenceDiagram
    participant G as Garuda
    participant L as Lead
    participant A as Agents
    G->>L: task, agents, rules (fresh session, throwaway copy)
    L-->>G: tasks block
    G->>A: one task each, in their own copies
    A-->>G: notes and changes
    G->>G: check scope, combine accepted changes
    G->>L: every task so far, latest notes, the diff
    L-->>G: more tasks, or a summary block
    G->>G: on summary, apply every change once (all or nothing)
```
<!-- verify after #1236 -->

1. **Lead turn.** A fresh session of the lead role starts in a **throwaway
   copy** of the work so far, with its role's own permissions. It can read the
   code and, if its role allows, run the tests. Nothing it changes is kept. It
   replies with a `tasks` block, or with a `summary` block when the work is
   done.
2. **Garuda checks the tasks.** Each agent must exist, task IDs must be unique,
   two editing tasks in the same round may not share files, and `inputs` must
   name finished tasks. A reply Garuda cannot use gets **one** retry in a fresh
   lead session, with a `[garuda]` line naming the problem.
3. **Agents work.** Up to `max_parallel` tasks run at once. Each agent runs in
   its own copy with its own role's harness, model and permissions, and ends
   with a `notes` block: its status, what it did, the files it changed, how it
   checked them and any open issues.
4. **Garuda checks each task.** A change outside the task's `paths`, or any
   change in a read-only task (`paths: []`), fails that task. A failed task is
   reported to the lead; the run goes on. Accepted changes are combined into
   one internal **integration copy**.
5. **Next lead turn.** The lead sees every task so far with its status, the
   latest notes in full (older notes shortened), a short diff of the round and
   how many rounds and tasks are left. It sends more tasks or a summary.
6. **Finish.** On `summary`, Garuda applies the integration copy's changes to
   your workspace **once, all or nothing**, and the flow goes on to its next
   step. The summary becomes the step's `summary` output.

<!-- verify after #1236 -->

### Rounds and the integration copy

Each round starts from the work of the rounds before it. Garuda keeps that work
in its integration copy, and touches your workspace only at the end:

```mermaid
flowchart TD
  ws[("your workspace")] -- "copied once at the start" --> integ["integration copy"]
  integ -- "a fresh copy per task" --> r1["round 1 tasks"]
  r1 -- "accepted changes" --> integ
  integ -- "a fresh copy per task" --> r2["round 2 tasks"]
  r2 -- "accepted changes" --> integ
  integ -- "on summary: applied once" --> ws
```
<!-- verify after #1236 -->

- If your workspace changed while the step ran, **nothing is applied**.
  For a long run, use `isolation: worktree` on the flow, so nothing else
  touches its checkout.
- When `max_rounds` is reached, the lead gets one last turn, which must be a
  `summary`.
- If two rounds in a row change nothing and every task fails, the step stops
  with a clear reason.

<!-- verify after #1236 -->

## The lead's reply

The lead ends each turn with one of two blocks, written as Garuda artifact
blocks like the [research lead's](research-flows.md#the-tasks-block):
<!-- verify after #1236: the block syntax and the task ID rules -->

- **`tasks`**: a JSON list of tasks for the next round;
- **`summary`**: the final answer, which ends the step.

It may also write a **`plan`** block. Garuda keeps the latest plan and sends it
back to the lead on every turn.

Each task has five keys:

| Key | What it says |
|---|---|
| `id` | The task's name, unique in the run. Garuda adds the round in front, so `fix-auth` in round 2 becomes `r2-fix-auth` |
| `agent` | Which agent does it: a name from `agents` |
| `task` | What to do, written so the agent needs nothing else to start |
| `paths` | The files or folders this task may change. `[]` means a read-only task that only answers in its notes |
| `inputs` | Earlier task IDs whose notes this agent should get. The lead picks what each agent sees |

<!-- verify after #1236 -->

A first turn, with a plan and two tasks:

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

A later turn calls the coder back with a narrower task, and gives the tester
the notes of both earlier tasks:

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

<!-- verify after #1236 -->

The lead is told to work like this, in short: delegate, don't do the work
itself; one stage per turn; run tasks in parallel only when they are
independent and on different files; make each task self-contained; check
results before building on them; call an agent back with a narrower task when
needed; put shared interfaces in an earlier round; give sequential work to one
agent; usually three tasks or fewer per round.
<!-- verify after #1236 -->

## Configuration

An orchestrate step has one key, `orchestrate`, in place of `role`:

| Key | Default | Allowed | Meaning |
|---|---|---|---|
| `lead` | required | a role name | The role that plans, hands out tasks and writes the summary. It may also back an agent; each is its own session |
| `agents` | required | 1 to 16 entries | The agents the lead may give tasks to (below) |
| `max_rounds` | 3 | 1 to 5 | Rounds of agent tasks. The lead takes up to `max_rounds + 1` turns, the last a summary |
| `max_parallel` | 3 | 1 to 6 | Tasks per round, run at once. Also limited by `harnesses.<id>.max_parallel` for each harness |

An agent is written in one of two ways:

```yaml
agents:
  coder: "Writes and changes code."          # the name is the role
  docs:                                      # the mapping form
    role: writer                             # default: the agent's name
    prompt: "Updates the README and docs for the change."
    web: true                                # may search and fetch public web pages
```

- With the mapping form, two agents can share one role with different prompts.
- A prompt follows the rules of a step `prompt`: 1 to 4,000 characters.
- `web: true` lets that agent search and fetch public web pages, as a research
  worker may. Default `false`.

**The session cap.** Every lead turn may take one retry, so a step can start
at most `2 x (max_rounds + 1) + max_parallel x max_rounds` sessions. That number
may be at most 30, or the configuration is refused when it loads. The defaults
give at most 17.

| `max_rounds` | Largest `max_parallel` |
|---|---|
| 1 | 6 |
| 2 | 6 |
| 3 | 6 |
| 4 | 5 |
| 5 | 3 |

**Other step keys.** The step's output is `summary` (the lead's final answer);
its file changes land in your workspace. `inputs`, `prompt` and `limits` work
as on other steps. `limits` (the deadline and the silence watchdog) apply to
**each** session on its own, the lead's and every agent's; a session that runs
past them is a failed task, or a failed lead turn. The step refuses
`write_policy`, `review`, `retries`, `long_run`, `on_result`, `max_hops` and
`repeat_watch`. Every key is in the
[Configuration reference](../reference/configuration.md#flows).
<!-- verify after #1236: limits per session -->

**Roles.** The lead and every agent must run on an external harness (Claude
Code, Codex, OpenCode, Pi, oh-my-pi, Goose, Cursor) and must not be read-only
(`permissions: readonly` or `write_policy: no-edits`). For a read-only task,
the lead writes `paths: []` instead; that works with any agent.

**Tool approvals.** No one answers an agent's approval requests during the
step. A request its role's `approvals.allow` does not cover is denied and
recorded. Give editing agents a permissions mode that lets them edit, and
allow the commands they need, such as your test command.
<!-- verify after #1236 -->

## Example: four runtimes in one team

A lead on Claude Code with Opus, and agents on Pi, Codex and Claude Code with
Sonnet. A plain reviewer step reads the result afterwards.

```yaml title="~/.agent/garuda.yaml"
version: 1
roles:
  boss:
    harness: claude
    model_id: opus
    permissions: smart
    approvals:
      allow: ["python -m pytest*"]     # the lead may run the tests in its throwaway copy
  coder:
    harness: pi
    permissions: yolo                  # Pi's lowest level; pick its model in Pi's own settings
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
    harness: claude
    model_id: opus
    permissions: smart
    harness_mode: default              # asks before every change; unanswered in a flow
harnesses:
  claude: {max_parallel: 2}
flows:
  mixed-team:
    description: A Claude lead splits the work across Pi, Codex and Claude agents.
    isolation: worktree                # its own checkout, so nothing else changes it
    limits: {silence_min: 30}          # each session stops after 30 silent minutes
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
      - {id: review, role: reviewer, inputs: [summary], outputs: [review]}
```

```bash
garuda config check --probe
garuda flow run mixed-team -t "Add rate limiting to the public API"
garuda flow show latest
```

<!-- verify after #1236: the live mixed-runtime run -->

Pi's model is not set with `model_id`: Garuda refuses it for Pi
([What each harness supports](subscriptions.md#what-each-harness-supports)).
<!-- verify after #1237: flow show lists every task with its agent, runtime and model -->

## What it can't do (yet)

- **No live chat between agents.** Agents talk only through the lead: it reads
  their notes and passes them on with `inputs`. An agent cannot message
  another while it works, and the lead does not steer a running agent.
- **Git workspace required.** The copies are made with Git, so your workspace
  must be a Git repository, as for [parallel editing](defining-flows.md#parallel-editing).
  For work with no code, such as a report, the agents' files (`report.md`) are
  applied the same way.
  <!-- verify after #1236: the code for a workspace that is not a Git repository -->
- **Terminal runs only, for now.** A flow with an orchestrate step is refused
  before it starts (`flow.orchestrate_unsupported`) when it runs checked
  (`--check`), from the dashboard, as an owned, queued or background run, or as
  a quota recovery continuation. Confined copies (`approvals.confined_copies`)
  apply only to checked and dashboard runs, so they never apply here yet. Run
  it with `garuda flow run NAME` from a terminal.
- **No branching flows.** A flow that uses `on_result` or check steps cannot
  have an orchestrate step yet. Use two flows.
- **No independent review on the step.** `review: {by: …}` is refused; put a
  plain reviewer step after it, as in the [example](#example-four-runtimes-in-one-team).
- **Not every role yet.** Native-loop roles (`harness: native`) and read-only
  roles cannot lead or be agents in this version. Both are planned.

## Cost

Every session starts with the harness's own context before Garuda's prompt:
about **22,000 tokens** before any work.

| Run | Sessions | Overhead before any work |
|---|---|---|
| One agent (`garuda run`) | 1 | about 22k tokens |
| A typical run: 3 rounds of 3 tasks, plus 4 lead turns | about 13 | about 290k tokens |
| The cap | 30 | about 660k tokens |

Research on agent teams puts them at **3 to 10 times** the cost of one agent.
To spend less:

- lower `max_rounds` and `max_parallel`;
- use a cheaper model for agents that do simple work, and keep the strong
  model for the lead;
- give the step only the agents it needs: the lead sees every agent and may
  use them all.

## Troubleshooting

| Code | What happened | What to do |
|---|---|---|
| `config.orchestrate_disabled` | The switch is off, so the configuration is refused when it loads | Set `flows: {orchestrate: true}` in `~/.agent/settings.yaml` |
| `flow.orchestrate_disabled` | The switch was turned off after the configuration loaded | The same |
| `flow.orchestrate_unsupported` | The flow runs where the step cannot run yet: `--check`, the dashboard, an owned, queued or background run, or quota recovery | Run `garuda flow run NAME` from a terminal, without `--check` |
| `flow.orchestrate_role_unsupported` | The lead or an agent runs on the native loop or is read-only | Use external harness roles that may edit their own copies |
| `flow.orchestrate_unavailable` | This Garuda version has no run loop for the step yet | Remove the step, or upgrade and resume the flow |

<!-- verify after #1236: the loop's own stop codes (bad lead replies, failed rounds, workspace changed, not a Git repository) -->

Every code, with its full meaning, is in
[Troubleshooting: flow start and configuration](../reference/troubleshooting.md#flow-start-and-configuration).
A refusal when the configuration loads names the exact key, such as
`flows.solve.steps[0].orchestrate.agents.coder`.

## See also

- [Defining a flow](defining-flows.md): the other step kinds.
- [Research flows](research-flows.md): a lead with web-research workers.
- [Parallel editing](defining-flows.md#parallel-editing): one round of
  editing workers, combined with no model.
- [`flows`](../reference/configuration.md#flows) and
  [`flows.orchestrate`](../reference/configuration.md#flowsorchestrate-in-settingsyaml)
  in the Configuration reference.

## Next steps

<div class="grid cards" markdown>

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
