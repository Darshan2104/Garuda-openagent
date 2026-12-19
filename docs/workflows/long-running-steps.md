# Long-running steps

Let one flow step work for hours, with a deadline, a silence watchdog and a pause when it stops making progress.

<p class="gd-facts" markdown>Before you start: a flow with a step on an external
harness such as Claude Code or Codex ([Defining a flow](defining-flows.md)) ·
`long_run` does not apply to native steps</p>

A flow step can work for hours. Two keys make that safe: `limits` gives a step
a deadline and a silence watchdog, and `long_run` lets one step run over many
turns of its harness, starting fresh sessions with a brief of the work so far
and pausing when it stops making progress. Add `isolation: worktree` and each
attempt is checkpointed in a worktree of its own.

Use these keys for an overnight build, a large port or refactor, or any step
you will not watch.

## Quick example

```yaml title="garuda.yaml"
flows:
  overnight:
    description: One long build step in an isolated worktree.
    isolation: worktree          # your checkout is untouched until you merge
    limits: {silence_min: 30}    # every step: stop after 30 silent minutes
    steps:
      - id: build
        role: coder              # an ACP role (Claude Code, Codex, ...)
        outputs: [summary]
        limits: {deadline_min: 600, tool_silence_min: 120}
        long_run: {max_hours: 8, session_turns: 15, session_hours: 2,
                   max_turns: 150, no_progress_turns: 3}
```

```bash
garuda flow run overnight -t "Port the parser to the new AST, one module per turn" --check "python -m pytest -q"
garuda flow show latest
```

While the step runs, `garuda flow show latest` prints a `live:` line with the
turn it is on and how long it has been silent ([Live status](#live-status)).
Leave `--check` out on macOS: [checked flows](checked-flows.md) run on Linux
only. A complete file with its role is in the
[examples gallery](examples.md#long-run-worktree).

```mermaid
flowchart LR
  turn["Garuda sends a turn<br/>and records what changed"] --> d{"What now?"}
  d -- "every output is there" --> done(["step done"])
  d -- "outputs missing" --> again["another turn,<br/>same session"]
  d -- "session full or old" --> fresh["fresh session<br/>with a brief"]
  d -- "no progress, or<br/>the budget is used" --> pause(["step pauses"])
  click fresh "#session-rotation-and-briefs" "Session rotation and briefs"
  click pause "../recovery/#what-to-do-when-a-flow-stops" "What to do when a flow stops"
```

Another turn and a fresh session both start the loop again. A paused step
continues with `garuda flow resume`.

## Step limits

Without `limits` a step has no deadline and nothing watches whether its
harness is still working, so an agent that is alive but silent holds the flow
and its workspace until you stop it. Set `limits` on a step, or on the flow as
the default for every step, in whole minutes:

| Key | Range | What happens |
|---|---|---|
| `deadline_min` | 1 to 10080 (7 days) | When the step has run this long, Garuda cancels the turn, stops the agent and stops the flow with `flow.step_deadline`. A native step stops at its next turn boundary |
| `silence_min` | 1 to 1440 | An external step whose harness sends nothing for this long, while no tool call runs and no approval waits, stops with `flow.step_silent` |
| `tool_silence_min` | 1 to 1440, not shorter than `silence_min` | The silence limit while a tool call runs (a long build or test). Default 120 when `silence_min` is set |

An approval waiting for an answer never counts as silence. Either stop is an
ordinary stopped receipt with the code and the harness's last stop reason;
it is never retried by `retries`, and `garuda flow resume FLOW_ID` runs the
step again from the workspace as it was left.

With `flows.protections: true` in the user-level `settings.yaml`, a flow that
sets neither `silence_min` nor `tool_silence_min` (in `limits` or in the step)
gets a 30-minute silence watchdog and a 120-minute one while a tool call runs.
An explicit silence key in the flow or the step wins entirely, and
`deadline_min` is never defaulted. A resumed flow keeps the value it started
with. `garuda run` parents and queued background runs never take it.

!!! warning "A checked step that may run longer than one hour must set `limits.deadline_min`"
    In a [checked flow](checked-flows.md) each step's worker enforces its own
    deadline and exits cleanly. Without a deadline the supervisor kills the
    worker at 3,600 seconds, and because a killed worker cannot prove its
    cleanup, the flow is quarantined with `flow.step_backstop`. With
    `deadline_min` the backstop moves to the deadline plus 10 minutes.

## Long steps: the turn loop

Without `long_run` a step sends one prompt. With it, an external (ACP) step
runs over many turns. Its first prompt asks the agent to work toward the next
milestone and end each turn with a progress block
(`<garuda-artifact type="progress">…</garuda-artifact>`, which is never passed
on). After each turn Garuda records its own facts (the stop reason, denied
actions, files changed since the step began and a hash of that change, the
turn count, the progress note) and decides:

| After a turn | Garuda |
|---|---|
| Every declared output is there (none declared: `end_turn`) | Finishes the step |
| `end_turn`, `max_tokens` or `max_turn_requests` without the outputs | Sends another turn in the same session, naming the missing outputs |
| An action was denied and the turn ended | Sends another turn: continue without it, or record that it needs approval |
| The harness refused (`refusal`) | Stops: `flow.step_refused` |
| `session_turns` or `session_hours` reached, the context 80% full, or the session closed | Starts a fresh session with a brief |
| No measured progress for `no_progress_turns` turns | Pauses: `flow.step_no_progress` |
| The same tool call failed the same way five times (`flows.protections` only) | Ends the turn, starts one fresh session; a second time pauses: `flow.step_repeated_failure` |
| `max_hours` or `max_turns` reached | Pauses: `flow.step_deadline` or `flow.step_max_turns` |
| A transient harness error (exit mid-turn, overload, 5xx, reset connection) | Waits 5 s, 30 s, then 120 s and starts a fresh session; the fourth stops the step |

| `long_run` key | Range (default) | Meaning |
|---|---|---|
| `max_hours` | 1 to 24 (12) | The step's whole budget and its deadline (the shorter of this and `limits.deadline_min`) |
| `session_turns` | 1 to 200 (20) | Turns before a fresh harness session |
| `session_hours` | 1 to 24 (4, or `max_hours` if shorter) | Hours before a fresh session; may not exceed `max_hours` |
| `max_turns` | 1 to 1000 (200) | The most turns the step sends |
| `no_progress_turns` | 1 to 50 (3) | Turns with no measurable change before the step pauses |

`long_run: {}` takes every default. A usage limit is never retried inside the
loop; the step stops as any step would ([Recovery](recovery.md#usage-limits)).

### A tool call that keeps failing

With `flows.protections: true`, every ACP flow step (a plain step too, not only
a `long_run` step) is watched for one tool call that fails five times in one
turn with exactly the same result; a wait or poll, or a successful change, between
attempts starts the count again. Garuda cannot block a harness's tool call, so this
is detection after the fact: it cancels the turn, which closes the harness
session, and sends one more turn in a fresh session of the same step (the task,
a `[garuda]` note, and the call and its error as fenced data). If the same
happens again, or the step runs in a confinement container whose one harness
process cannot be restarted, the step pauses with `flow.step_repeated_failure`;
it is never retried or routed automatically, and `garuda flow resume FLOW_ID`
runs it again as a new attempt. The receipt's `repeated_failure` list and
`garuda flow show` name the call. Calls that succeed, fail differently, depend on
the time, were denied by Garuda or start a detached process never count.

## Session rotation and briefs

Staying in one session keeps the harness's context and its prompt cache; a
fresh session costs a new context but clears a full one. A fresh session runs
in the same Garuda step session (same lease, baseline and approvals). Its
first prompt is the step's prompt again plus one **rotation brief** built only
from Garuda's records:

- why the previous session ended, and which attempt this is;
- how earlier attempts settled, the turns and sessions so far, the hours used;
- the files changed since the step's first attempt, with the hash of that
  change, and the outputs still missing;
- fenced as data, the actions denied in the last turn and the agent's last
  progress note, marked as its own account to check against the workspace.

A brief is at most 8,000 characters, redacted again, and trimmed in a fixed
order with every cut stated. It is not restored model state. A **new attempt**
of a long step (after `flow resume`, a crash continuation, a quota
continuation or a retry) starts with the same kind of brief, whose first line
says why the step restarted.

## The repair turn

When a turn ended normally but the declared output blocks are missing,
malformed or too large, Garuda asks the same harness session once, with a
short `[garuda]` prompt, for only the blocks and no file changes. If the
repair does not give good blocks, the original stop stands
(`flow.output_missing`, `flow.artifact_malformed`, `flow.artifact_too_large`).
This applies to every ACP step with outputs, with or without `long_run`.

## Cut-off turns

Garuda treats a turn the harness ended at its output token limit
(`max_tokens`) or request limit (`max_turn_requests`) as an ordinary finished
turn, so `garuda run` and the SDK are unchanged. In a flow, with
`flows.protections: true` in your user-level
[settings](../reference/configuration.md#flowsprotections-in-settingsyaml)
(off by default), a plain step counts such a turn as finished only when every
output it declares is in that reply, complete (a step without outputs never
does). Otherwise it gets one continuation in the same session, a short
`[garuda]` prompt that names the limit and asks the agent to carry on (and, if
the step has outputs, to give every output block again, complete, in the reply
that finishes the task: a block cut off in the last turn is written again from
its opening tag, and earlier replies are not read for outputs). If that turn is
cut off too, or the session is no longer live, the step stops with
`flow.step_cut_off`; `garuda flow resume` runs it again and the step's
`retries` retry it. A refusal in the continuation stops the step with
`flow.step_refused`. A step with `long_run` keeps its own turn loop.

The policy applies to an ACP step run in a flow (`garuda flow run`, a checked
flow and its owned workers), including the terminal reviewer of a review loop
(it runs once per review round and is not retried by `retries`). It does not
apply to the members of a parallel group, to the lead or workers of a
`delegate` step, or to `garuda run`.
`garuda flow show` lists the continuation and the stop.

## Live status

While a step runs, `garuda flow show FLOW_ID` prints what it is doing now,
without taking a lease or writing anything:

```text title="What you should see"
flow build-and-review: running
  live: step build (attempt 2), turn 7 in 2 harness session(s), 1 rotation(s), 5 continuation(s)
    session 3f0c…; started 2026-11-27T10:00:00+00:00; last activity 42s ago (2026-11-27T11:41:18+00:00)
    last turn: next (stop reason end_turn); context 120000/200000 (60%); deadline 2026-11-27T22:00:00+00:00
    silence: tool_running (idle 42s of 7200s tool-call limit)
  last checkpoint: 3 (build attempt 1: stopped) at 2026-11-27T10:58:02+00:00
```

The `silence:` state is `ok`, `tool_running` (a tool call is in flight),
`approval_parked` (a permission request waits for a person; this never counts
as silence), `warn` (idle for 80% of the limit that applies now) or `over` (the
watchdog stops the turn). A paused flow prints its stop code and
`paused after step STEP (attempt N)`, with the reset time for a quota wait.
Every turn is a line in the flow's `progress/STEP-ATTEMPT.jsonl`.

Only a running attempt gets the `live:` line. When nothing runs, the line
describes the last attempt instead, for example
`last attempt: step build (attempt 1), stopped (process exited), no turn progress recorded`.
A plain (not long) step writes no progress records, so its turn counts are on
its attempt's measure line.

`garuda flow show --json` carries the same under `live`, and the dashboard
reads the same view. Useful fields: `running`, `state`, `step`, `attempt`,
`session_id`, `turns`, `rotations`, `continuations`, `last_turn_at`,
`last_activity_at`, `idle_sec`, `deadline_at`, `context_used`,
`context_size`, `silence_state`, `silence_limit_sec`,
`tool_silence_limit_sec`, `tool_in_flight`, `approval_parked`,
`last_checkpoint`, `paused`, and `recent_turns` (the last 10 turns). Unknown
facts are `null`. Whether a tool call is in flight or an approval is parked
comes from `progress/STEP-ATTEMPT.status.json`, written only for an ACP step
with `limits` or `long_run`.

## Worktree isolation and checkpoints

With `isolation: worktree` (or `garuda flow run NAME --isolation worktree`)
the flow runs in its own linked worktree on a `garuda/<flow>` branch from your
`HEAD`. It holds the lease on the worktree, not on your checkout, and its
review packets and checks run against the worktree. `flow resume` goes back to
the same worktree and refuses if it is gone or was replaced.

At the end of every step attempt Garuda **checkpoints** the worktree: a commit
of its whole state, published only as `refs/garuda/<flow>/<n>`, with no branch,
index or `HEAD` change. An attempt that changed nothing adds none; a flow
keeps at most 64 (never dropping the first or last).

```bash
garuda flow show FLOW_ID
garuda flow rollback FLOW_ID --to 2
garuda sessions merge FLOW_ID --check "python -m pytest -q"
garuda sessions remove-worktree FLOW_ID
```

- `flow rollback` restores the worktree's files to a checkpoint. It works only
  on a worktree flow that is not running (`flow.running`,
  `flow.rollback_shared`), checkpoints the current state first so you can undo
  it, and leaves ignored files alone. The exception is an ignored file at a
  path the checkpoint holds (say `results.log`, ignored by a later step): the
  rollback replaces it, and its current content goes into the "before"
  checkpoint, so the printed undo command brings it back. A rollback changes
  the candidate, so a
  checked flow will not resume afterwards.
- `sessions merge` previews the merge, runs each check in Docker against the
  merged tree (read-only, no network) and publishes
  `refs/garuda/integration/FLOW_ID` with the `git merge --ff-only` command to
  apply it. It never changes your checkout.
- `sessions remove-worktree` deletes the worktree and its checkpoint refs; it
  refuses while the work is unpublished (`--force` to override).
  `sessions.keep_days` also prunes old flows' checkpoint refs.

!!! warning "A worktree is not confinement"
    A worktree is a separate place to edit, not confinement: the agent still
    runs as you.

## Run it under tmux

`garuda flow run` runs in the foreground and has no detach option. For a run
that outlives your terminal or SSH connection, start it inside tmux (or
screen):

```bash
tmux new -s overnight
garuda flow run overnight -t "Port the parser to the new AST" --check "python -m pytest -q"
```

Detach with ++ctrl+b++ ++d++ and reattach later with `tmux attach -t overnight`.
From another shell, `garuda flow show` lists recent flows and their state. If
the machine reboots, a checked flow can be resumed
([Crash continuation](recovery.md#crash-continuation-checked-flows)).

## With the native harness

`limits.deadline_min` applies to a native step; it stops at its next turn
boundary. The silence limits, `long_run` and the repair turn are for ACP
steps only: a flow-level `long_run` skips native steps, and a step-level one
refuses at start with `flow.long_run_unsupported`. A native step already runs
its own multi-turn loop within one attempt; see
[The Garuda harness](../harness/index.md).

## Limits and gotchas

!!! tip "Always set a silence limit"
    A long step without `limits` has no silence watchdog unless
    `flows.protections` is on for the flow (30/120 minutes): set `silence_min`
    to choose your own.

- `no_progress_turns` measures file changes and new outputs. A step that only
  reads for several turns pauses; raise the value for research-heavy steps.
- A parallel group cannot be `long_run`.
- A read-only checked step runs in one confinement container: it continues and
  repairs in that session but never rotates.

## See also

- How it works: [How one step runs for hours](../how-it-works/long-steps.md).
- [`flows`](../reference/configuration.md#flows) in the Configuration
  reference.
- [Recovery](recovery.md) and [Run, watch and resume](run-watch-resume.md).
- [Let one step work for hours](../use-cases/teams.md#let-one-step-work-for-hours)
  and [Run a flow in its own worktree](../use-cases/parallel.md#run-a-flow-in-its-own-worktree).
- [CLI reference](../reference/cli.md#garuda-flow-rollback).

## Next steps

<div class="grid cards" markdown>

-   :material-lifebuoy: **Recovery**

    ---

    Continue a step after a pause, a usage limit or a crash.

    [:octicons-arrow-right-24: Recover a flow](recovery.md)

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    Follow a long flow from another shell and get notified.

    [:octicons-arrow-right-24: Read](run-watch-resume.md)

-   :material-view-grid-outline: **Examples gallery**

    ---

    A complete overnight flow in its own worktree.

    [:octicons-arrow-right-24: Open the example](examples.md#long-run-worktree)

</div>
