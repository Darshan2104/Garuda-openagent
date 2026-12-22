# How one step runs for hours

A step with `long_run` keeps one external harness working over many turns and
fresh sessions, while Garuda decides after every turn whether to continue,
start over with a brief, or pause.

```mermaid
flowchart TD
    T["A turn ends"] --> R{"Did the model refuse?"}
    R -->|yes| S1["Stop: flow.step_refused"]
    R -->|no| O{"All declared outputs present?"}
    O -->|yes| F["Finish the step"]
    O -->|no| L{"Budget or no-progress limit hit?"}
    L -->|yes| P["Pause with a resumable stop"]
    L -->|no| X{"Session too long, too full or closed?"}
    X -->|yes| RO["Rotate: fresh session and a brief"]
    X -->|no| N["Next turn in the same session"]
    N --> T
    RO --> T
    click P "../../workflows/recovery/" "Recovery after a stop"
    click RO "#step-3-rotating-to-a-fresh-session" "Rotating to a fresh session"
    click L "../../workflows/long-running-steps/" "Long-running steps: limits"
    click F "../handoff/" "How agents hand work to each other"
```

## In one paragraph

A normal flow step sends one prompt and waits for one answer. A step with
`long_run` keeps going: after every turn Garuda measures what changed in the
workspace and decides whether to send another turn, start a fresh harness
session with a short brief of the work so far, or pause the step. The agent's
own claims never count as progress; only changed files and finished outputs
do. Time, turn and silence limits bound the step, and every pause can be
continued with `garuda flow resume`.

**In brief**

- A normal flow step sends one prompt. A `long_run` step adds a hook that runs
  after every turn and returns one of three decisions: next turn, rotate, or
  finish.
- Every decision uses Garuda's own measurements (stop reason, changed files,
  a hash of the change, turn and time counts), not the agent's claims.
- *Rotating* closes the harness session and starts a fresh one with the same
  task and a bounded brief built from Garuda's records.
- Deadlines, silence limits and turn budgets bound the step; turns without
  measured progress pause it.
- A flow with `isolation: worktree` works in its own Git worktree and is
  checkpointed on private refs after every attempt.

## The configuration

A step opts in with a `long_run` block. A flow-level `long_run` applies to all
of the flow's ACP steps, and a step's own keys win over it. This is the
`overnight` flow from `examples/long-run-worktree/garuda.yaml`:

```yaml
flows:
  overnight:
    isolation: worktree
    limits: {silence_min: 30}
    steps:
      - id: build
        role: coder
        outputs: [summary]
        limits: {deadline_min: 600, tool_silence_min: 120}
        long_run:
          max_hours: 8
          session_turns: 15
          session_hours: 2
          max_turns: 150
          no_progress_turns: 3
```

Keys that are not set take the defaults in `garuda/flows/long_step.py`:

| Key | Default | Meaning |
| --- | --- | --- |
| `max_hours` | 12 | Whole budget of the step; also its deadline. |
| `session_turns` | 20 | Turns in one harness session before a rotation. |
| `session_hours` | 4 | Hours in one harness session before a rotation (never more than `max_hours`). |
| `max_turns` | 200 | Turns across all sessions of the attempt. |
| `no_progress_turns` | 3 | Turns in a row without measured progress before a pause. |

The turn loop runs only on ACP steps, where the agent is an external harness
such as Claude Code or Codex. A step that sets `long_run` on a native role
stops with `flow.long_run_unsupported`; a flow-level `long_run` simply skips
native steps.

## Step 1: the first prompt

The engine (`garuda/flows/engine.py`) builds the step prompt as for any step,
then appends a fixed first-turn line. It tells the agent to work toward the
next milestone in each turn, to end each turn with a `progress` block, and to
give the declared output blocks only when the whole task is done:

```text
<garuda-artifact type="progress">what is done; what is next</garuda-artifact>
```

Anything the engine adds after that line (a brief from an earlier attempt, a
quota or retry note) belongs to this attempt's first prompt only. When the
loop later starts a fresh session, it resends only the part before the line,
so a stale note is never repeated next to a fresh brief.

`max_hours` also becomes the step's deadline. If `limits.deadline_min` is
shorter, the shorter one wins.

## Step 2: after every turn

The mechanism lives in `garuda/runtime/turn_hook.py`. `run_acp_task` sends
one prompt; when its caller passes an `after_turn` hook, it hands the hook a
`TurnReport` of Garuda's own facts about the turn:

- the turn number in the run and in the current harness session;
- the harness's raw stop reason (`end_turn`, `max_tokens`, `refusal`, ...);
- whether Garuda denied an action, and the denied actions' descriptions;
- the harness's last context report (tokens used and window size), when it
  sends one;
- the ACP error, if the turn raised one;
- elapsed time in the run and in this session, and whether the session can
  still take a prompt.

Without the hook (`garuda run`, the SDK, the ACP server) a run sends exactly
one prompt.

The flow's policy for the hook is `StepTurns` in `garuda/flows/long_step.py`.
Before deciding, it measures the workspace: the paths changed since the
step's first-attempt baseline, and a SHA-256 over the HEAD commit plus each
changed path's fingerprint. Then it decides, in the order the diagram at the top of this page shows.

In more detail, in the order the code checks:

1. **Refusal.** A `refusal` stop reason is never continued. The step stops
   with `flow.step_refused`.
2. **Done.** Every declared output block is present and well formed (or, with
   no outputs declared, the turn ended `end_turn`): finish.
3. **Repair.** A malformed or too-large output block at `end_turn` gets one
   repair turn in the same session, asking for only the blocks and no file
   changes. There is at most one repair per attempt.
4. **Progress.** A turn counts as progress if it is the first turn, the change
   hash moved, more declared outputs are present than before, or the change
   cannot be measured at all. Change Garuda cannot measure is never counted
   against the step; the time and turn budgets still bound it.
5. **Limits.** `no_progress_turns` stale turns in a row pause the step with
   `flow.step_no_progress`. Reaching `max_hours` pauses it with
   `flow.step_deadline`; reaching `max_turns` with `flow.step_max_turns`.
   With `flows.protections`, a turn the repeat watch ended (one tool call
   failing the same way five times in one turn, `garuda/acp/repeat_watch.py`)
   gets one fresh session and a note; a second one pauses the step with
   `flow.step_repeated_failure`. Garuda cannot block a harness's own tool
   call, so this is detection after the fact. The watch covers every ACP role
   step in a flow, plain steps included; a `repeat_watch` key on the step or
   the flow turns it off (`false`) or on without the switch (`true`).
6. **Rotation.** The session is rotated when it reached `session_turns` or
   `session_hours`, when the harness reports its context at least 80% full,
   or when the harness closed the session.
7. **Continue.** Otherwise Garuda sends another turn in the same session.

The continue prompt is short and made of `[garuda]` lines: the turn number,
why the last turn stopped (its output token limit or the harness's request
limit), which outputs are still missing, and, if Garuda denied an action, the
denied actions fenced as data with the instruction to continue without them or
to note in the progress block that they need approval.

A plain step without `long_run` has no loop, but with `flows.protections: true`
it gets one continuation when a turn ends at `max_tokens` or
`max_turn_requests` and its outputs are not all present: one `[garuda]`
prompt, never the repair wording, in the same session. When the step has
outputs the prompt asks for every output block again, complete, in the reply
that finishes the task (outputs are read from the last reply only; a cut block
is restarted from its opening tag). The policy covers plain ACP steps in a flow
(`garuda flow run`, checked flows and their owned workers) and the terminal
reviewer; parallel group members and `delegate` leads and workers do not get it. A second cut-off, or a
closed session, stops the step with `flow.step_cut_off` (retried by `retries`,
resumable). Garuda's stop-reason mapping is unchanged; this is flow policy only.

A refusal is checked for plain steps too, with or without the switch. When the
last turn of a plain external-harness step ended `refusal`, the engine records
the attempt `stopped` with `flow.step_refused` and drops its outputs, even if
the reply held every output block (`FlowRunner._refused_turn` in
`garuda/flows/engine.py`). A refused turn is never recorded as done and never
retried; `garuda flow resume` runs the step again.

## Step 3: rotating to a fresh session

A *rotation* closes the harness session (its process reaped, its usage
recorded) and starts a new one inside the same Garuda step session. The
workspace lease, the evidence baseline and the approval broker stay the same;
the role's options and mode check are applied again. The first prompt of the
new session is:

1. the step's task prompt (everything before the first-turn line);
2. the first-turn line, once;
3. one *brief*.

The brief comes from `rotation_brief` in `garuda/flows/memory.py`. It is built
only from Garuda's records: the attempt's progress records, the outputs still
missing, the step's earlier attempts from their receipts, and, in a review
round 2 or later, the round being worked on. Agent-written text (progress
notes, denied action descriptions) is redacted and fenced as data. The brief
is capped at 8,000 characters and trimmed in a fixed order (notes first, then
earlier attempts, then the file list), so the same records always give the
same brief.

Transient harness errors also rotate: a harness that exited mid-turn, or an
ACP error whose text names an overload, a 5xx status or a dropped connection.
Garuda waits 5, 30 and then 120 seconds before each new session and gives up
after three transient errors in one attempt. A usage limit is never retried
here; it stops the step so quota recovery can handle it (see
[how quota recovery works](quota-recovery.md)).

Steps without `long_run` use the same rule for what counts as transient, one
level up: with `infra_wait: true` on the flow (or `flows.protections` on), the
step stops with the resumable `flow.infra_wait` and the process that ran the
flow waits and runs the step again. See
[How a flow runs, step by step](flow-engine.md#8-stops).

An owned step whose read-only harness runs inside a Docker container cannot
rotate. There the loop still continues and pauses, but never starts a new
session.

## Step 4: the progress file

Every turn appends one JSON line to the attempt's progress file,
`<flow session>/flow/progress/<step>-<attempt>.jsonl`. The file is
owner-only, opened without following links, and bounded to 2,000 records and
4 MiB; past that, one `truncated` record is written and recording stops. A
write failure never stops the step. Each record holds the turn's facts and
the decision, under these keys:

```text
turn, at, session, session_turn, native_session_id, stop_reason,
approval_denied, denied, elapsed_sec, context, error, note,
outputs_missing, changed_total, changed, change_hash, decision, reason
```

A rotation record also carries the brief that was sent. The first line is a
`start` record written as the first turn begins, so `garuda flow show` can
show a running step before its first turn ends.

Beside it, `garuda/flows/live_status.py` writes
`<step>-<attempt>.status.json`: whether a tool call is in flight and whether
an approval is parked. It is written only when that state changes, at most
once a second.

When the attempt settles, its receipt gains the loop's counts: `turns`,
`rotations`, `continuations`, `repairs`, the harness session ids and the path
of the progress file. If the attempt was interrupted before the loop could
report, the counts are recovered from the progress file and marked
`turn_loop_source: "progress"`, so nobody mistakes them for a finished loop's
figures.

## The silence watchdog

A step's `limits` (in minutes) are enforced inside the ACP adapter
(`garuda/acp/adapter.py`), below the turn loop:

- `deadline_min`: the turn running when it passes is cancelled, and the step
  stops with `flow.step_deadline`.
- `silence_min`: the most time allowed since the harness last sent a
  notification or request.
- `tool_silence_min`: the silence limit while a tool call is in flight. If
  only `silence_min` is set, it defaults to the larger of `silence_min` and
  120 minutes.

With `flows.protections: true`, an ACP step in a flow that sets no silence
limit at all gets `silence_min: 30` and `tool_silence_min: 120`
(`default_limits` in `garuda/flows/protections.py`). An explicit limit on the
flow or the step always wins, and `deadline_min` is never defaulted.

While an approval is parked waiting for a person, silence is not counted.
When the watchdog fires, the turn is cancelled, the agent stopped, and the
step stops with `flow.step_silent`. Deadline and silence stops, like usage
limits, never reach the turn hook and are never retried. `garuda flow resume`
runs the step again as a new attempt; for a `long_run` step, that attempt's
first prompt carries a brief of why it restarted and how far the earlier
attempts got.

## Worktree isolation and checkpoints

With `isolation: worktree` (in the flow, or `--isolation worktree` on
`garuda flow run`), the flow runs in a linked Git worktree on its own
`garuda/<session-id>` branch under Garuda's worktrees directory
(`garuda/workspace/worktrees.py`). Your checkout is not touched, and its
uncommitted changes are not carried over.

After each step attempt's receipt is written, the engine records a checkpoint
(`garuda/flows/checkpoints.py`):

1. Build a tree of the worktree's full state (tracked edits, deletions and
   untracked files that `.gitignore` does not exclude) with a temporary index.
2. If the tree equals the last checkpoint's, record nothing new.
3. Otherwise create a commit whose parent is the worktree's HEAD and publish
   it only as `refs/garuda/<flow session>/<n>`, with a create-only ref update.
4. Append a line to `<flow session>/flow/checkpoints.jsonl`.

The branch, index and HEAD of both your checkout and the worktree never
change. At most 64 checkpoints are kept per flow; past that the oldest are
pruned, never the first or the last. A failed checkpoint is noted in the file
and the flow goes on. When a new worktree flow starts, the refs of flows whose
newest checkpoint is older than `sessions.keep_days` are pruned, unless that
flow's worktree is still leased.

A stopped worktree flow can be restored to one of its checkpoints:

```bash
garuda flow show latest
garuda flow rollback latest --to 3
```

Rollback first checkpoints the current state, so it can itself be undone,
then switches the worktree's files to the checkpoint's tree. HEAD, branch and
index stay as they were. You bring the result into your branch with
`garuda sessions merge <session>`.

## Why it works this way

- **Long contexts degrade and fill up.** Rotating on turns, hours or an 80%
  full context gives the agent a clean window. The brief carries only what
  Garuda recorded, so nothing the agent misremembers about earlier work is
  replayed as fact.
- **Progress is measured, not reported.** An agent can claim progress
  forever. The change hash and the output count are things Garuda computes
  itself, so a stuck agent is paused after a few turns instead of spending
  hours of quota.
- **Every stop is resumable.** Pauses and liveness stops write a receipt and
  name `garuda flow resume`. The progress file survives a crash, so even an
  interrupted attempt reports how far it got.
- **Your checkout stays yours.** Worktree isolation keeps an overnight run
  away from your working copy, and checkpoints on private refs give restore
  points without moving any branch.

## Next steps

<div class="grid cards" markdown>

-   :material-battery-clock-outline: **Next explainer: quota recovery**

    ---

    What happens when a step hits the account's usage limit, and how the flow continues after the reset.

    [:octicons-arrow-right-24: How quota recovery works](quota-recovery.md)

-   :material-timer-cog-outline: **Set up a long step**

    ---

    Step limits, the `long_run` keys, rotation, cut-off turns, live status and worktree checkpoints.

    [:octicons-arrow-right-24: Long-running steps](../workflows/long-running-steps.md)

-   :material-lifebuoy: **Recover after a pause**

    ---

    What each stop code means and how to continue a paused or interrupted step.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

</div>

Also: [How a flow runs, step by step](flow-engine.md), [How agents hand work to each other](handoff.md) and [How workspaces isolate commands](workspaces.md).
