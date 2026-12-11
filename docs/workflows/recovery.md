# Recovery

A flow can stop half-way: a step fails, you press Ctrl-C, the machine
reboots, or a harness hits its usage limit. Garuda records an intent before
each step and an immutable receipt after it, so it knows exactly which steps
finished. `garuda flow resume` continues from there and never runs a finished
step again; when Garuda cannot prove a step is really over, it refuses rather
than guess.

Read this page when `garuda flow show` says a flow stopped and you want to
know whether, and how, to continue it.

## Quick example

```bash
garuda flow show latest          # "stopped at step build: flow.step_failed: ..."
garuda flow resume latest
```

## What to do when a flow stops

Start with `garuda flow show FLOW_ID`: its `stopped at step STEP: CODE` line
says what happened.

| What happened | `flow show` says | What to do |
|---|---|---|
| A step failed, gave no usable output, or hit its `limits` or a `long_run` pause | `flow.step_failed`, `flow.output_missing`, `flow.step_deadline`, `flow.step_silent`, `flow.step_no_progress`, `flow.step_max_turns`, … | `garuda flow resume FLOW_ID` |
| A Claude step hit its usage limit, flow without checks | `flow.quota_wait`, `paused on a usage limit until …` | After the reset, `garuda flow resume FLOW_ID`, or let [scheduled recovery](#automatic-quota-recovery) continue it |
| A Claude step hit its usage limit, checked flow | `paused on a usage limit until …; resumes after the reset` | Nothing: the `flow run` process waits and continues ([details](#usage-limits-in-checked-flows)) |
| A Codex step hit its usage limit | `flow.step_failed` with a usage-limit `cause:` | `garuda flow resume FLOW_ID` once your quota is back, or let scheduled recovery continue it |
| Ctrl-C or SIGTERM during a step, checked flow | `flow.interrupted` | `garuda flow resume FLOW_ID` runs the step again |
| Ctrl-C, SIGTERM or a kill during a step, flow without checks | `interrupted`, or still `running` after a kill | Resume refuses (`flow.quarantined`): make sure nothing from the step still runs, inspect the workspace, start a new flow |
| The `garuda` process was killed outright (SIGKILL, out of memory, reboot), checked flow | still `running` | `garuda flow resume FLOW_ID` continues once Garuda proves the step's processes are gone ([Crash continuation](#crash-continuation-checked-flows)) |
| The flow waits at a [sign-off step](defining-flows.md#sign-off-steps) | `flow.signoff_wait`, `sign-off pending at …` | `garuda flow signoff FLOW_ID` to see and answer it, then `garuda flow resume FLOW_ID` |
| A sign-off was rejected with no note or no rounds left, or its `timeout_min` passed | `flow.signoff_rejected`, `flow.signoff_expired` | Resume stops again and never approves; start a new flow |
| A sign-off flow was started while `approvals.signoff_steps` is off, or its sign-off records under the flow's `signoffs/` folder cannot be read | `flow.signoff_disabled`, `flow.signoff_unreadable` | Turn the setting on in your user config, or inspect the records; nothing was approved. Start a new flow if a record is damaged |
| The reviewer still requested changes after the last round | `flow.review_changes_requested` | Resume refuses; start a new flow, perhaps with a higher `max_rounds` |
| The flow was started from the dashboard | any stop | Resume it on the dashboard; `garuda flow resume` refuses with `flow.operation_managed` |

A resumed step gets its task prompt again; after a usage-limit pause, with a
note that it continues saved work. A [long step](long-running-steps.md#session-rotation-and-briefs)
also gets a brief of how far its earlier attempts got. While the flow's own
process still holds its workspace, `flow resume` from another terminal refuses
with `flow.resume_in_progress` and changes nothing.

## Interruptions and quarantine

In a flow **without checks**, steps run inside the `garuda flow run` process.
A step that was launched but has no receipt (Ctrl-C, SIGTERM or a kill during
the step) is **quarantined**: Garuda cannot prove the step's harness is gone,
so it never runs that step again, and `flow resume` refuses with
`flow.quarantined`, naming the step and attempt. Check that nothing from the
step still runs, inspect the workspace (`git status`), then start a new flow.

- An interruption between two steps leaves no such step; resume continues.
- A harness that refused to start (for example `role.start_failed` from a
  logged-out harness) leaves a stopped receipt once Garuda proved it gone, so
  resume runs the step again.
- If closing a step's harness failed, the flow stops quarantined
  (`flow.cleanup_unproved`) and resume refuses, naming both failures.

A **checked** flow runs each step in a supervised worker, so it can settle an
interrupted step itself: once the worker tree (and any confinement container)
is proved closed, the attempt is recorded as a settled `flow.interrupted` stop
and `flow resume` reruns it.

## Checked flows: what resume accepts

A checked CLI flow resumes after a settled step failure, a step's own deadline
or silence limit, a `long_run` pause, a role refusal before the prompt (such as
`role.start_failed` or `role.model_unavailable`), missing or unstorable output,
an invalid review, a confinement refusal, `flow.interrupted`,
`flow.quota_wait` or `flow.signoff_wait`. If a reviewer returned no usable review, the reviewer runs
again on the same candidate, and the invalid review never counts as a round.
Any other stop before the checks began (for example
`flow.review_changes_requested`) refuses with `flow.stop_not_resumable`.

Resume also requires the saved check request, an unchanged workspace identity
and candidate, matching configuration (including the flow's definition), and
complete step and evidence records. Once the check phase has begun, resume
never replays steps: a flow interrupted during its checks runs them again in a
fresh phase, as long as the workspace is still the exact candidate. A changed
workspace refuses with `flow.verification_reconciliation_required`.

## Crash continuation (checked flows)

When the `garuda` process of a checked flow dies hard mid-step (SIGKILL, the
OOM killer, a reboot), `garuda flow resume FLOW_ID` continues it without a
manual recovery, but only when Garuda can **prove** the step's whole process
tree is gone:

- the attempt's launch record shows it ran under the subreaper, and its
  supervisor and worker processes no longer exist;
- the flow's process and the lease owner are dead, and no live process carries
  that owner's lineage (a helper that left with `setsid` still does);
- every recorded confinement container is gone, and the lease and capacity
  slots are released.

Then the killed attempt is recorded as `flow.interrupted` with the proof, and
the step runs again under the original checks. If anything cannot be proved,
nothing is written, and the refusal (`flow.interrupted_unsettled`, or
`flow.recovery_required` while the flow's process may still run) says what is
uncertain, for example a surviving process by pid. Stop it and resume again.

```bash
garuda runtime recover --session FLOW_ID
```

`runtime recover` proves the same, releases the lease and slot and records the
flow `interrupted` (`flow.owner_lost`) without continuing it. Use it when a
refusal asks for it, or when you want the workspace back without resuming.
An attempt with no launch record can never be continued; start a new flow.

### Interrupted attempts' turn counts

An interrupted long step never finishes its loop, so its receipt takes the
last known turn counts from its progress file (`turn_loop_source: "progress"`).
A turn still in flight when it stopped is not counted.

## Usage limits

- **Claude** reports when its limit resets. A Claude step that hits its limit
  stops the flow with `flow.quota_wait` and records the reset
  (`stop.cause.limit`), in checked and unchecked flows alike.
- **Codex** keeps `flow.step_failed`, with a usage-limit `cause:`. Resume once
  your quota is back.
- A usage limit is never retried by `retries` or inside a `long_run` loop.

### Usage limits in checked flows

A checked flow waits out a Claude limit itself. The attempt settles first (its
worker proved closed, its receipt written); then the `garuda flow run` process
waits until two minutes after the reset and continues the flow exactly as
`flow resume` would, under the original checks. While it waits it prints:

```text
[garuda] build (attempt 1): paused on the Claude five_hour limit until 2026-11-26 15:00 UTC; this process waits and then continues the flow under its original checks. If it stops, `garuda flow resume FLOW_ID` continues it.
```

If the limit is hit again it waits again, but only for a strictly later reset;
a stale or missing reset leaves a plain `flow.quota_wait` stop. If the waiting
process stops, `garuda flow resume FLOW_ID` continues the flow: before the
reset it waits first, after it runs the step at once. While another process is
still waiting, resume refuses with `flow.quota_wait` and names it.

### Automatic quota recovery

For flows **without checks**, `garuda recovery enable` installs an hourly job
(a user crontab entry, or a LaunchAgent on macOS) that continues eligible
quota-stopped flows: a Claude step two minutes after its reported reset, a
Codex step once a fresh quota read shows quota available. It covers only
sequential flows started with `garuda flow run` after you enabled it; checked,
dashboard and parallel flows, and flows with `retries`, show an `unsupported`
recovery reason instead. Set-up, status and cancellation are in
[Scheduled recovery](../features/scheduled-recovery.md).

```bash
garuda recovery enable
garuda recovery status
garuda recovery cancel FLOW_ID
```

## Dashboard-started flows

A flow started from the dashboard is resumed only through the dashboard's own
resume, under the plan and authority its start admitted; `garuda flow resume`
refuses with `flow.operation_managed`. The dashboard applies the same proof
after a hard kill, and continues a `flow.quota_wait` stop only once the reset
has passed. See
[Resume a dashboard flow](../guides/web-dashboard.md#resume-a-dashboard-flow).

## With the native harness

Native steps are recovered by the same rules: intents, receipts, quarantine
and crash proofs do not depend on the harness. The usage-limit pause is
Claude-only, so a native step whose provider refuses for quota stops with
`flow.step_failed`; resume it when the provider accepts calls again. See
[The Garuda harness](../harness/index.md).

## Limits and gotchas

- A flow without checks cannot resume a step interrupted mid-way. For
  unattended flows, add `--check` (Linux) so interruptions are resumable.
- Resume reads `garuda.yaml` as it is now. A checked flow refuses if the flow
  definition, the configuration sources or the workspace changed.
- `flow rollback` changes the candidate, so a checked flow will not resume
  after it.
- Do not delete lease or capacity records by hand; use
  `garuda runtime recover --session FLOW_ID`.

## See also

- How it works: [How quota recovery works](../how-it-works/quota-recovery.md).
- [Run, watch and resume](run-watch-resume.md#resume-a-stopped-flow).
- [Scheduled recovery](../features/scheduled-recovery.md) and
  [Continue quota-stopped Codex and Claude flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows).
- [CLI reference](../reference/cli.md#garuda-flow-resume) and
  [`garuda runtime recover`](../reference/cli.md#garuda-runtime-recover).
- [Troubleshooting: flow resume and recovery](../reference/troubleshooting.md#flow-resume-and-recovery).
