# Recovery

When a flow stops half-way, `garuda flow show` tells you why and `garuda flow resume` continues it without running a finished step again.

<p class="gd-facts" markdown>Before you start: a flow that stopped
([Run, watch and resume](run-watch-resume.md)) · its id, or `latest`</p>

A flow can stop half-way: a step fails, you press Ctrl-C, the machine
reboots, or a harness hits its usage limit. Garuda records an intent before
each step and an immutable receipt after it, so it knows exactly which steps
finished. `garuda flow resume` continues from there and never runs a finished
step again; when Garuda cannot prove a step is really over, it refuses rather
than guess.

Read this page when `garuda flow show` says a flow stopped and you want to
know whether, and how, to continue it.

## Quick example

Use this first, whatever stopped the flow: read the stop, then resume.

```bash
garuda flow show latest
garuda flow resume latest
```

```text title="What you should see"
flow plan-build-review: stopped
  stopped at step build: flow.step_failed: …
```

```text title="What you should see after the resume"
[garuda] plan (attempt 1) (earlier run): done
[garuda] build (attempt 1) (earlier run): stopped
[garuda] build (attempt 2): done
[garuda] review (attempt 1): done
```

## Can I resume?

The stop line that `garuda flow show` prints decides what to do next.

```mermaid
flowchart TD
  show["garuda flow show FLOW_ID"] --> q{"What does the<br/>stop line say?"}
  q -- "a step failed, a limit,<br/>flow.interrupted" --> resume["garuda flow resume FLOW_ID"]
  q -- "flow.quota_wait" --> wait["wait for the reset,<br/>then resume"]
  q -- "flow.signoff_wait" --> sign["garuda flow signoff,<br/>then resume"]
  q -- "flow.quarantined" --> fresh["inspect the workspace,<br/>start a new flow"]
  q -- "flow.review_changes_requested" --> fresh
  wait --> resume
  sign --> resume
  click wait "#usage-limits" "Usage limits"
  click fresh "#interruptions-and-quarantine" "Interruptions and quarantine"
  click sign "../run-watch-resume/#sign-off-between-steps" "Sign off between steps"
```

The table below has every case.

## What to do when a flow stops

Start with `garuda flow show FLOW_ID`: its `stopped at step STEP: CODE` line
says what happened.

| What happened | `flow show` says | What to do |
|---|---|---|
| A step failed, gave no usable output, or hit its `limits` or a `long_run` pause | `flow.step_failed`, `flow.output_missing`, `flow.step_deadline`, `flow.step_silent`, `flow.step_no_progress`, `flow.step_max_turns`, `flow.step_cut_off`, `flow.step_repeated_failure`, … | `garuda flow resume FLOW_ID` |
| The model refused the step's task | `flow.step_refused` | Garuda never continues a refusal by itself and never records the step as done: change the task or the role, then `garuda flow resume FLOW_ID` |
| A Claude step hit its usage limit, flow without checks | `flow.quota_wait`, `paused on a usage limit until …` | After the reset, `garuda flow resume FLOW_ID`, or let [scheduled recovery](#automatic-quota-recovery) continue it |
| A Claude step hit its usage limit, checked flow | `paused on a usage limit until …; resumes after the reset` | Nothing: the `flow run` process waits and continues ([details](#usage-limits-in-checked-flows)) |
| A Codex step hit its usage limit | `flow.step_failed` with a usage-limit `cause:` | `garuda flow resume FLOW_ID` once your quota is back, or let scheduled recovery continue it |
| Ctrl-C or SIGTERM during a step, checked flow | `flow.interrupted` | `garuda flow resume FLOW_ID` runs the step again |
| Ctrl-C or SIGTERM during a step, flow without checks, step's processes proved gone | `flow.interrupted` | `garuda flow resume FLOW_ID` runs the step again as a new attempt |
| Ctrl-C or SIGTERM during a step, flow without checks, not proved (a process still runs, the scan was inconclusive, or a Docker or native step) | `flow.quarantined`, with what is uncertain | Resume refuses with the same reason: make sure nothing from the step still runs, inspect the workspace, start a new flow |
| The `garuda` process was killed outright (SIGKILL, out of memory, reboot), flow without checks | still `running` | Resume refuses (`flow.quarantined`): make sure nothing from the step still runs, inspect the workspace, start a new flow |
| The `garuda` process was killed outright (SIGKILL, out of memory, reboot), checked flow | still `running` | `garuda flow resume FLOW_ID` continues once Garuda proves the step's processes are gone ([Crash continuation](#crash-continuation-checked-flows)) |
| The flow waits at a [sign-off step](defining-flows.md#sign-off-steps) | `flow.signoff_wait`, `sign-off pending at …` | `garuda flow signoff FLOW_ID` to see and answer it, then `garuda flow resume FLOW_ID` |
| A sign-off was rejected with no note or no rounds left, or its `timeout_min` passed | `flow.signoff_rejected`, `flow.signoff_expired` | Resume stops again and never approves; start a new flow |
| A sign-off flow was started while `approvals.signoff_steps` is off, or its sign-off records under the flow's `signoffs/` folder cannot be read | `flow.signoff_disabled`, `flow.signoff_unreadable` | Turn the setting on in your user config, or inspect the records; nothing was approved. Start a new flow if a record is damaged |
| A worker of a parallel editing step failed (no notes, outside its paths, unreadable copy) | `flow.step_failed` with cause `delegate.workers_failed`; nothing applied | `garuda flow resume FLOW_ID` runs only the failed workers again |
| An `orchestrate` step hit a usage limit, failed, stalled or was interrupted before its changes were applied | `flow.quota_wait`, `flow.step_failed`, `flow.tasks_invalid`, `flow.output_missing`, `flow.orchestrate_stalled`, `flow.orchestrate_session_refused`, `flow.interrupted`; nothing applied | `garuda flow resume FLOW_ID` keeps the finished rounds and tasks ([details](#resuming-an-orchestrate-step)) |
| A configuration file (`garuda.yaml`, `settings.yaml`, an agent definition) is in a folder other users can write to or own, for example a `~/.agent` made under `umask 002` | `flow.source_folder_untrusted`, naming the file and the folder | `chmod go-w FOLDER`, then `garuda flow resume FLOW_ID` ([details](../reference/troubleshooting.md#flow-step-stops)) |
| A read-only (`no-edits`) step changed the workspace | `flow.no_edits_changed`, naming the changed paths | Nothing is reverted: remove or restore the paths yourself, then `garuda flow resume FLOW_ID` (it refuses, naming the paths, while they are still there); a checked or dashboard flow cannot resume: start a new flow |
| A parallel editing step was interrupted after it started writing the workers' changes | `flow.quarantined` (`flow.delegate_combine_recorded` only if Garuda's records disagree and a later attempt would start) | Resume refuses: inspect the workspace (`git status`), then start a new flow |
| The reviewer still requested changes after the last round | `flow.review_changes_requested` | Resume refuses; start a new flow, perhaps with a higher `max_rounds` |
| The flow was started from the dashboard | any stop | Resume it on the dashboard; `garuda flow resume` refuses with `flow.operation_managed` |

A resumed step gets its task prompt again; after a usage-limit pause, with a
note that it continues saved work. A [long step](long-running-steps.md#session-rotation-and-briefs)
also gets a brief of how far its earlier attempts got. While the flow's own
process still holds its workspace, `flow resume` from another terminal refuses
with `flow.resume_in_progress` and changes nothing.

## Interruptions and quarantine

In a flow **without checks**, steps run inside the `garuda flow run` process.
Each harness a step starts gets a token for the run in `GARUDA_OWNER_LINEAGE`,
and its child processes inherit it. On Ctrl-C or SIGTERM during a step, Garuda
closes the harness, then looks for any live process that still carries the
token (`/proc` on Linux, one `ps -E` snapshot on macOS):

- **None found**, and the step ran a host harness: the attempt is recorded
  `stopped` with `flow.interrupted` and the proof, the command prints that
  stop and exits 143 on SIGTERM or 130 on Ctrl-C, and `garuda flow resume
  FLOW_ID` runs the step again as a new attempt.
- **Otherwise** (a process still carries the token, the scan was inconclusive,
  the step ran in Docker or was a native step, or a parallel editing step had
  started writing the workers' changes): the attempt is
  **quarantined** with `flow.quarantined`, and the reason says what is
  uncertain. Garuda never runs it again, and `flow resume` refuses with the
  same reason. Make sure nothing from the step still runs (the reason names any
  process left), inspect the workspace (`git status`), then start a new flow.
  In a [worktree flow](defining-flows.md#isolation-shared-or-worktree) the quarantined attempt gets
  no checkpoint, because a process may still be writing, and `garuda sessions
  merge` refuses the flow (`integration.flow_unsettled`).

A step that was launched and never settled (a SIGKILL, a crash, a second
signal, or a run with [scheduled quota recovery](#automatic-quota-recovery)
turned on, which skips the scan) is quarantined the same way when you resume.
The scan sees only processes that inherited the token. It cannot see a child
process that cleared its whole environment, or work a step handed to another
long-lived service: a process started through an already running tmux server
(`tmux new -d`), the Docker daemon (`docker run -d`), systemd (`systemd-run
--user`) or launchd (`launchctl`, `open` on macOS) is that service's child, not
the harness's, so it is outside the proof and may still run after a
`flow.interrupted` stop. A checked flow (`--check`) proves more, and makes every
interruption resumable, including read-only steps in Docker.

- An interruption between two steps leaves no such step; resume continues.
- A harness that refused to start (for example `role.start_failed` from a
  logged-out harness) leaves a stopped receipt once Garuda proved it gone, so
  resume runs the step again.
- If closing a step's harness failed, the flow stops quarantined
  (`flow.cleanup_unproved`) and resume refuses, naming both failures.

### Parallel editing leftovers

A [parallel editing step](defining-flows.md#parallel-editing) keeps its files in
the flow's folder inside its session (`garuda flow show FLOW_ID` names the
session):

- `flow/copies/<random>/work`: one copy of your workspace per lead turn and
  worker. Deleted when the attempt ends, however it ends.
- `flow/delegate/<step>-<attempt>/base`: Garuda's copy of your workspace as
  the attempt started. Deleted when the attempt ends, however it ends.
- `flow/delegate/<step>-<attempt>/patches/`: each finished worker's change, as
  a binary Git patch. Kept while the step is stopped or quarantined (a resume
  reuses them; you can read them with `git apply --stat`), deleted with every
  earlier attempt's folder once the step is done.

If the `garuda` process itself was killed, nothing is deleted. Whatever is
left goes with the flow's session when the session is deleted.

### Resuming an orchestrate step

An `orchestrate` step records each of the lead's decisions before its tasks start,
and each task when it finishes, with its patch and notes. `garuda flow resume
FLOW_ID` runs the step as a new attempt that:

- keeps every finished round and every finished task of the round that stopped. A
  task that failed stays failed, and the lead is told;
- runs the tasks a usage limit or an interruption cut off, and a lead turn that
  failed or gave no usable reply;
- after `flow.orchestrate_stalled`, runs the last round's tasks again and counts
  failed rounds from zero.

Garuda rebuilds the work from your workspace and checks every stored patch again as
it did the first time. A patch, notes, plan or summary that is missing or changed is
not used: that task or lead turn runs again, and so does everything after it.

The step starts over when anything the work depended on changed: the task, the
step's inputs or prompt, the lead, an agent (role, prompt, `web`), a role's runtime,
model or permissions, or the workspace. `max_rounds`, `max_parallel` and `limits`
may change. A project `garuda.yaml` that Git does not ignore is part of the
workspace, so editing it starts the step over too; to raise `max_rounds` for a
resume, keep the flow in your user `garuda.yaml`.

One attempt counts at most 30 sessions. Work it reuses counts as when it ran;
sessions whose work was lost do not, so a resume has as much room as the stopped
attempt had. All attempts of the step together may start 90 sessions, then it stops
with `flow.orchestrate_sessions_spent`.

With [`review`](defining-flows.md#review-or-check-an-orchestrate-step) on the step, a
flow stopped at the review resumes with the reviewer only. One stopped inside a
review round resumes that round, with the findings, and reuses only that round's
work; the 90 sessions are per review round.

An attempt that began writing its changes into your workspace is never run again
(`flow.quarantined`), and neither is one of an unchecked `garuda flow run` whose
`garuda` process was killed: inspect the workspace, then start a new flow. The step's copies of the workspace are
deleted when an attempt ends. Its patches
(`flow/orchestrate/<step>-<attempt>/round-<N>/`) stay until the flow's session is
deleted.

In a checked flow (`--check`) and a flow started from the dashboard, every lead and
agent session is a supervised worker:

- stopping the flow or the dashboard before the changes are applied settles the step as
  `flow.interrupted`. Continue with `garuda flow resume FLOW_ID`, or the dashboard's
  Resume for a flow it started;
- if the process was killed, the same resume continues once Garuda proves every session
  the attempt launched is gone, and only if nothing was being applied and the workspace
  is unchanged. It reuses only work whose session was proved closed. A read-only session's
  Docker container can outlive the killed process: the resume then refuses and names it.
  Run the `docker rm -f NAME` it prints, then resume again;
- a checked flow's stored patches are part of its evidence: if one is missing or
  changed, resume and the checks refuse instead of running the task again.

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

What happens when a step runs out of quota depends on the harness and on
whether the flow is checked.

```mermaid
flowchart TD
  hit["A step hits its usage limit"] --> h{"Which harness?"}
  h -- "Claude Code" --> qw["flow stops: flow.quota_wait<br/>(reset time recorded)"]
  h -- "Codex" --> sf["flow stops: flow.step_failed<br/>(usage-limit cause)"]
  qw -- "checked flow" --> self["the flow run process waits,<br/>then continues by itself"]
  qw -- "flow without checks" --> rec{"garuda recovery enable<br/>before the flow started?"}
  sf --> rec
  rec -- "yes" --> auto["the hourly job resumes it<br/>after the reset"]
  rec -- "no" --> manual["you run<br/>garuda flow resume"]
  click self "#usage-limits-in-checked-flows" "Usage limits in checked flows"
  click auto "#automatic-quota-recovery" "Automatic quota recovery"
```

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

```text title="What you should see"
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

!!! warning "Enable it before you start the flow"
    Only flows started after `garuda recovery enable` are covered. It does not
    adopt a flow that is already stopped; resume that one yourself.

### Keep the harness version a flow started with

A global `npm` upgrade during a long pause changes the harness a resumed step
launches. For Codex, quota recovery then refuses (`quota account or CLI
version changed since admission`). With `harnesses.managed_versions` on in
`~/.agent/settings.yaml` (see the
[configuration reference](../reference/configuration.md#harnessesmanaged_versions-in-settingsyaml)),
Garuda can install harness versions side by side and keep the one each flow
started with until that flow ends:

```yaml title="~/.agent/settings.yaml"
harnesses:
  managed_versions: true
```

```bash
garuda runtime install claude 0.110.1        # @agentclientprotocol/claude-agent-acp
garuda runtime install codex 2.9.0           # @agentclientprotocol/codex-acp
garuda runtime install codex-cli 0.163.0     # @openai/codex, for Codex quota recovery
garuda recovery enable                       # records the pinned Codex CLI
garuda doctor                                # which copy each harness launches
garuda flow show FLOW_ID                     # harness claude: 0.110.1 at ... (managed)
```

- `runtime install ID VERSION` runs `npm install --prefix` into
  `~/.agent/harnesses/ID/VERSION/` and pins that version. Use an exact
  version. For a harness Garuda knows no package for, add `--package NAME`.
  Garuda does not touch your login; the harness keeps using your own CLI login.
- A new flow records the pinned copies (path and version) when it starts and
  holds them. Every step of that flow, including a resume after a usage-limit
  pause, runs those copies, even after you install a newer version. Only new
  flows get the new pin.
- A version is removed only when nothing needs it: it is not pinned, no
  running, stopped or paused flow holds it, and quota recovery does not record
  it. A hold ends when its flow completes or its session is deleted.
- If an admitted copy is gone (removed by hand), the step refuses and names
  the version to reinstall. It never falls back to another copy.
- A harness with no pin keeps today's lookup: the first copy on `PATH`.
  `flow show` lists the path and version an in-process step launched; a step
  run by an owned worker (checked and dashboard flows) is not listed.
- `garuda doctor` warns with `harness.path_differs_from_pin` when the copy on
  `PATH` reports another version than the pin, and notes `harness.unpinned`
  for a harness without a pin.

??? note "Design"

    The pin is the store's `current` file; a flow's admission is the
    `harness_admission` record in its session plus a hold file under
    `~/.agent/harnesses/holds/`. Launch resolution reads the admission first, then
    the pin, then `PATH`. The Codex quota check on resume is unchanged; it passes
    because the recorded Codex CLI path is a versioned copy that an upgrade does
    not rewrite.

??? question "Not in this version"

    - No `runtime versions`, `runtime use` or manual prune command; `install` sets
      the pin and pruning is automatic.
    - No automatic install or upgrade.
    - Docker-confined (`no-edits`) steps are unchanged; the image owns its
      adapter version.
    - A dashboard flow's owned fallback probe chooses its harness without the
      admission. Plain owned steps use it.
    - `garuda run --runtime ID`, chat and handoff use the current pin but take no hold.
    - A stopped flow you never resume keeps its hold until its session is deleted.
    - Running `garuda recovery enable` again after installing a newer `codex-cli`
      records the new copy, and paused Codex flows then refuse as before.

## Infrastructure failures (network, provider, harness exit)

Off by default. Turn it on per flow in `garuda.yaml` (or for every flow with
`flows.protections: true`, below):

```yaml title="garuda.yaml"
flows:
  overnight:
    infra_wait: true
    steps:
      - {id: build, role: coder, retries: 1}
```

A step whose harness session failed because the harness exited mid-turn, or
because its agent error names an overload, a 5xx or a dropped connection
(`connection reset`, `socket hang up`, `network error`, ...), then stops with
the resumable `flow.infra_wait` instead of `flow.step_failed`. The rule is
the one long steps already use between their turns. It covers plain steps,
a reviewed step and its reviewer (the reviewer runs again on the same
candidate, in the same round), a parallel group when every member that failed
failed this way (one wait for the group, not one failure per member), and a
delegate step's lead, its citer, or a round where every worker failed this way.

With `flows.protections: true` in the user-level `settings.yaml`, a flow that
does not set `infra_wait` gets it on where a process waits: `garuda flow run`,
`garuda flow resume` (checked or not) and the SDK's `start`/`resume`. An explicit
`infra_wait: false` in the flow turns it off again. A dashboard flow, a
`garuda flow follow` round and a quota recovery continuation get no default,
because no process waits for them. With an explicit `infra_wait: true` they stop
with `flow.infra_wait`, and the message says no process is waiting: the dashboard's
Resume or `garuda flow resume` runs the step again. A resumed flow keeps the value it started with, and
`garuda run` parents and queued background runs never take it.

The `garuda flow run` or `garuda flow resume` process (and the SDK's
`start`/`resume`) waits, then continues the flow exactly as `garuda flow
resume` does, with the next attempt of the same step. While it waits it prints:

```text title="What you should see"
[garuda] build (attempt 1): infrastructure failure; this process waits 30s (wait 1) and then runs the step again. If it stops, `garuda flow resume FLOW_ID` continues it.
```

- **Bounded.** The waits are 30 s, 2 min, 5 min, 10 min, then 15 min each,
  and one step's run of such failures waits at most 1 hour in total. Past
  that the flow stops with `flow.infra_wait` marked `capped`, whose message
  says the wait budget is used; `garuda flow resume FLOW_ID` runs the step
  again with a fresh budget.
- **Not a retry.** An attempt that stopped with `flow.infra_wait` does not
  use up the step's `retries`. With `flows.protections` on, a failed read-only
  plain step also gets one automatic retry
  ([Protections](defining-flows.md#protections-flowsprotections)); an
  explicit `retries` wins (the note says which kind of retry it is). With the
  switch on, a retried plain step, and the first attempt of a `flow resume`
  whose next step is a plain one, is also told what the previous attempt's
  receipt recorded. Garuda's own facts are stated directly: why it runs again,
  the stop code, the declared outputs it did not produce, the recorded cause,
  the harness's `stop_reason` and, for a step that may edit, how many files
  Garuda measured as changed in the workspace while that attempt ran (each
  attempt's session measures from its own start, so edits by earlier attempts
  are not counted, and a change anyone else made meanwhile is). The stop
  message, the cause detail and up to 20 of those file names follow, redacted
  again and fenced as data. The note is at most 1,500 characters: the error
  text is trimmed first, then the file names. A reviewed step keeps its round
  brief, a branching revisit is not a resume, and a long step gets its resume
  brief instead.
- **Unclear is a failure.** A usage limit, a deadline or silence stop, a
  refusal, a guard stop, an agent error that names none of the above, or a
  group or round where any failed member failed otherwise keeps today's
  stop. Quarantine rules are unchanged: an attempt whose process tree was
  not proved gone is never replayed.
- **Checked flows** (`--check`) wait only on a settled stop: the attempt's
  worker and every descendant proved closed and the resume checkpoint taken
  (Linux), as for usage limits. The continuation runs under the original
  checks.
- **One writer.** The flow is stopped and its workspace lease released while
  it waits; `garuda flow resume` refuses with `flow.infra_wait` while the
  waiting process is alive. If you change the workspace meanwhile, the next
  attempt starts from what is there.
- **Killed while waiting**, the flow keeps its settled `flow.infra_wait` stop;
  `garuda flow resume FLOW_ID` runs the step at once.
- `garuda flow show`, the dashboard and [notifications](run-watch-resume.md#get-told-when-a-flow-stops-or-waits)
  show the stop as a pause (kind `infra`).

??? question "Not in this version"

    - The schedule and the cap are fixed; there is no setting for them.
    - A dashboard-started or queued (`--bg`) flow, a `garuda flow follow` round and
      a quota recovery continuation get the resumable stop, but no process waits for
      it; its message says so.
    - Quota recovery's scheduled job does not continue an unchecked flow whose
      waiting process died; run `garuda flow resume`.
    - The `flows.protections` switch is the only global default; otherwise the key
      is set per flow.
    - No failure breaker across different flows.
    - A parallel group runs again in full, also the members that succeeded.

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
[The native harness](../harness/index.md).

## Limits and gotchas

!!! tip "Unattended flows: add checks"
    A flow without checks resumes a step interrupted mid-way only when Garuda
    proved its processes gone; a kill, a crash or a Docker step is never
    resumed. For unattended flows, add `--check`
    (<span class="gd-pill">Linux only</span>) so interruptions are resumable.

!!! warning "Do not delete records by hand"
    Do not delete lease or capacity records by hand; use
    `garuda runtime recover --session FLOW_ID`.

- Resume reads `garuda.yaml` as it is now. A checked flow refuses if the flow
  definition, the configuration sources or the workspace changed.
- `flow rollback` changes the candidate, so a checked flow will not resume
  after it.

## See also

- How it works: [How quota recovery works](../how-it-works/quota-recovery.md).
- [Run, watch and resume](run-watch-resume.md#resume-a-stopped-flow).
- [Scheduled recovery](../features/scheduled-recovery.md) and
  [Continue quota-stopped Codex and Claude flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows).
- [CLI reference](../reference/cli.md#garuda-flow-resume) and
  [`garuda runtime recover`](../reference/cli.md#garuda-runtime-recover).
- [Troubleshooting: flow resume and recovery](../reference/troubleshooting.md#flow-resume-and-recovery).

## Next steps

<div class="grid cards" markdown>

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    The commands to start, follow and continue a flow.

    [:octicons-arrow-right-24: Read](run-watch-resume.md)

-   :material-calendar-clock: **Scheduled recovery**

    ---

    Continue quota-stopped flows by an hourly job.

    [:octicons-arrow-right-24: Set it up](../features/scheduled-recovery.md)

-   :material-check-decagram: **Checked flows**

    ---

    Make every interruption resumable, and verify the result.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-help-circle-outline: **Troubleshooting**

    ---

    Every stop code with its cause and fix.

    [:octicons-arrow-right-24: Look up a code](../reference/troubleshooting.md#flow-resume-and-recovery)

</div>
