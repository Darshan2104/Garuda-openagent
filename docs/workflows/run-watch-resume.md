---
search:
  boost: 4
---

# Run, watch and resume

Start a flow with `garuda flow run`, follow it from any shell with `garuda flow show`, and continue it with `garuda flow resume` after it stopped.

<p class="gd-facts" markdown>Before you start: roles defined in `garuda.yaml`
([Your first flow](first-flow.md)) · a Git checkout with at least one commit ·
a logged-in harness for each role</p>

This page also covers approvals, notifications, the dashboard, exporting a
flow's record with `garuda flow export`, and how to stop a flow.

## Quick example

Use this for any flow, packaged or your own: run it, watch it from a second
shell, and resume it if it stopped.

```bash
garuda flow list
garuda flow run plan-build-review -t "Add a --version flag"
garuda flow show                      # in another shell: recent flows and their state
garuda flow show latest
garuda flow resume latest             # only if it stopped
```

```text title="What you should see"
[garuda] flow 5d4e57e4-… started (watch: garuda flow show 5d4e57e4-…)
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

## The states of a flow

A flow is `running` until it ends in one of three states. What you do next
depends on the state and, for a stopped flow, on its stop code.

```mermaid
flowchart LR
  run["garuda flow run"] --> running(["running"])
  running -- "every step done" --> completed(["completed"])
  running -- "a step failed, a limit,<br/>Ctrl-C, a pause" --> stopped(["stopped"])
  stopped -- "garuda flow resume" --> running
  running -- "a step Garuda cannot<br/>prove is over" --> quarantined(["quarantined"])
  quarantined -- "inspect, then" --> fresh["start a new flow"]
  click stopped "../recovery/#what-to-do-when-a-flow-stops" "What to do when a flow stops"
  click quarantined "../recovery/#interruptions-and-quarantine" "Interruptions and quarantine"
```

| State | Meaning | What to do |
|---|---|---|
| `running` | A step is in progress (`garuda flow show` lists it as `working` while the flow's process runs) | Watch it with `garuda flow show FLOW_ID` |
| `completed` | Every step finished. A checked flow also prints its verification verdict | Read the result with `garuda flow show latest` |
| `stopped` | The flow ended early with a stop code, for example `flow.step_failed`, `flow.interrupted` or `flow.quota_wait` | `garuda flow resume FLOW_ID`; [Recovery](recovery.md#what-to-do-when-a-flow-stops) lists every case |
| `quarantined` | Garuda could not prove a step was over, so it never runs that step again | Inspect the workspace and start a new flow |

## Run a flow

```bash
garuda flow run plan-build-review -t "Add bounded retry handling"
garuda flow run plan-build-review -f task.md --isolation worktree --check "python -m pytest -q"
```

| Flag | Use |
|---|---|
| `NAME` | A flow `garuda flow list` shows: packaged, user or project |
| `-t, --task TEXT` | The task every step receives. An empty task refuses (`task.missing`) |
| `-f, --file PATH` | Read the task from a file |
| `--workspace DIR` | The project (default `.`): a Git checkout with at least one commit |
| `--check COMMAND` | An acceptance check (repeatable; Linux only). Makes the flow [checked](checked-flows.md) |
| `--isolation MODE` | `shared` (your checkout) or `worktree` (the flow's own worktree). Default: the flow's `isolation`, else `shared` |

Before its first step starts, `flow run` writes the flow's id to **stderr**:

```text title="What you should see (stderr)"
[garuda] flow 5d4e57e4-… started (watch: garuda flow show 5d4e57e4-…)
```

On stdout it prints a line per step attempt, the review result and the
verification, then one JSON line:

```text title="What you should see (stdout)"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

A stopped flow prints `[garuda] flow stopped: CODE: MESSAGE` and ends with
`"state": "stopped"` and its `code`.

| Exit | Meaning |
|---|---|
| `0` | The flow completed |
| `2` | Refused before the first step: unknown flow, missing role, invalid `garuda.yaml`, missing workspace |
| `3` | The flow stopped |
| `130` | Interrupted by Ctrl-C, with a recorded `flow.interrupted` stop |
| `143` | Terminated by SIGTERM (`flow.interrupted`) |

A worktree flow also prints the worktree and the `garuda sessions merge`
command to integrate it.

## Find and watch a running flow

`flow show`, `flow export`, `flow resume` and `flow rollback` take the flow id,
a unique prefix of it, the flow's name, or `latest` (the newest flow in this
project). Lost the id? `garuda flow show` with no id lists this project's
recent flows, newest first, with their state (`working` while the flow's
process runs):

```bash
garuda flow show
garuda flow show --limit 5 --json
```

While a step runs, `garuda flow show FLOW_ID` adds a `live:` line with the
step, turn, last activity and silence state; see
[Live status](long-running-steps.md#live-status). It takes no lease, so you
can run it as often as you like.

## Read a flow with flow show

```text title="What you should see"
flow plan-build-review: completed
  review of build: approved; packet coverage: complete
  plan (attempt 1): done; outputs: plan; claude/MODEL_ID; 41.7s
    prompt ~67 tok (265 chars); sessions 1, turns 1, tool calls 4; peak context 21000/200000 (3 reports); USD 0.0310 reported; stop end_turn
```

`flow show` prints the state, the verification and each check, the review,
and one line per step attempt (status, outputs, harness and model, duration)
with a measure line under each. For a stopped flow it prints
`stopped at step STEP: CODE: MESSAGE`; when a step failed it adds the step
session's own `cause:` (for example a harness's `harness.limit_reached`).
`garuda sessions` lists one session per step attempt, and
`garuda sessions show ID` prints a step's full record. A flow that
[branches on step results](defining-flows.md#branch-on-a-step-result) adds a
`path:` line with the steps it took and its hop counts, for example
`path: build#1 -done-> check#1 -flow.step_failed-> fix#1 -done-> check#2 -done-> end (hops: check 1, fix 1)`.
An attempt that stopped the flow reads
`check#2 -flow.step_failed-> stopped (flow.max_hops_reached);`, followed by
`next: check#3`, the attempt `garuda flow resume` runs.
`garuda flow run` and `garuda flow resume` print the same line as
`[garuda] path: ...` after the step lines, which list attempts by step.

### Delegate steps in flow show

Under a [delegate step](research-flows.md)'s attempt, `flow show` prints one
line per worker round, the lead's final decision and, with a citer, the
citation pass, before the measure line:

```text
  research (attempt 1): done; outputs: notes, notes, notes, summary; claude/opus; 312.4s
    round 1: 2 workers, 2 done, 0 failed
    round 2: 2 workers, 1 done, 1 failed (r2-uk: ran past its deadline)
    lead: summary on turn 3
    citations: done
```

A round that hit a usage limit adds `N stopped on a usage limit`; a stopped
attempt ends with `lead: no summary (CODE)`, or `citations: failed (CODE)`
when the citation pass stopped it. The measure line counts every
session of the attempt. `--json` carries each delegate attempt's `delegate`
settings, `worker_role`, `rounds` (per round the lead's sessions and each
worker's task, label, session, status and reason), `final`, `leads` (every
lead session with its status) and `citation` (the citation pass's status,
reason and sessions, or `null` without a citer).

### Study a flow run

`garuda flow show FLOW_ID --json` prints the whole trajectory: state, stop,
review rounds, journal, and every attempt in launch order with its role
identity (harness, model and where it came from, effort, adapter version,
fallback), timings, input and output artifact digests, its step session's
outcome, approval counts and usage, plus `verification` and `checkpoints`.

Each attempt's `measure` says what it cost and how much context it used:
`prompt` (chars, estimated tokens and parts), `sessions`, `turns`,
`tool_calls`, `usage` (the harness's own reports: peak context, `cost_usd`
where the harness reports one; Claude does, Codex does not), `stop_reason`,
`approval_denied` and `liveness`. Usage keeps Garuda's metered total and the
harness's own report apart; they are never added.

- `model` is the model that ran and `model_source` where it came from: `role`
  (the role's `model_id`), `agent` (the model the harness reported, for a role
  that leaves the model to the harness) or `session` (a native step).
- `prompt.parts` lists the prompt's pieces in order (`task`, `preamble`, each
  `input`, `output_instructions`, `findings` or `brief`, `packet`, `note`).
  `est_tokens` is characters divided by 4, an estimate.
- `summary.measure` totals the flow: `sessions`, `turns`, `tool_calls`,
  `prompt_chars`, `prompt_est_tokens`, the largest `peak_context_used` and
  `reported_cost_usd` (`cost_complete` is true only when every attempt
  reported its whole cost).

Plain `flow show` prints one measure line per attempt, for example:

```text
prompt ~165 tok (659 chars); sessions 1, turns 1, tool calls 6; peak context 24953/200000 (12 reports); USD 0.0398 reported; stop end_turn
```

For a checked flow, `verification` holds the verdict and each check's
command (redacted), mode, exit code, duration and receipt, and `coverage`
says how far the records were proved; see
[What checked guarantees](checked-flows.md#what-checked-guarantees).
Receipts recorded by older Garuda versions report `null` for fields they did
not keep.

### Export a trajectory

```bash
garuda flow export latest --out flow.jsonl
garuda flow export latest --out -
```

`flow export` writes the same as owner-only JSONL: one `flow` record, the
`journal` records, each `attempt` followed by its step session's ACP `event`
records, one `check` record per flow check and a closing `summary`. Events are
exactly what the step session kept at your trace detail level; free text is
redacted again on the way out.

## Resume a stopped flow

```bash
garuda flow resume latest
```

Use it after any resumable stop: a failed step, a deadline, a usage limit
that has reset, or a Ctrl-C.

```text title="What you should see"
[garuda] plan (attempt 1) (earlier run): done
[garuda] build (attempt 1) (earlier run): stopped
[garuda] build (attempt 2): done
[garuda] review (attempt 1): done
```

`flow resume` continues a stopped flow in the workspace (or worktree) it ran
in. It never runs a finished step again: the step that stopped runs again as a
new attempt, from the workspace as that attempt left it, and the flow goes on.
A checked flow resumes under its original checks. It prints the same lines as
`flow run`, marking earlier attempts `(earlier run)`, and exits the same way.

A branching flow resumes where its record says it is, with the same hop
counts: an attempt that already settled is never run again, and after
`flow.max_hops_reached` the stopped step runs once more. A check step that
stopped the flow (`flow.check_failed`, `flow.check_timeout`,
`flow.check_unavailable`) runs its command again as a new attempt.

A delegate step resumes from its records: the new attempt reuses the lead
turns and workers the latest earlier attempt settled, when the step, task,
inputs and the lead and worker roles are unchanged, and runs only what is
missing. A citation pass is reused only for the same citer and the same summary
and notes; after a failed citation pass, or a citer that was added or changed,
only the citation pass runs again
([Failures and resume](research-flows.md#failures-and-resume)).

Resume refuses when it cannot continue safely: a step interrupted mid-way in a
flow without checks (`flow.quarantined`), a flow whose own process still runs
(`flow.resume_in_progress`), a flow started from the dashboard
(`flow.operation_managed`), or a reviewer that still requested changes. Which
stop allows what is in [Recovery](recovery.md).

## Approvals

A flow step has no one at a terminal to answer a harness's approval request:

- In a flow started with `garuda flow run`, a step's requests are **denied**
  at once, except shell commands its role's
  [`approvals.allow`](roles.md#commands-a-flow-step-may-run-without-you)
  list covers.
- A step started from the dashboard in the foreground asks the dashboard; the
  request waits there for up to 5 minutes, and no answer is a denial.
- A run queued from the dashboard (**Queue in background**) has its requests
  **parked** in the session's inbox for
  `approvals.park_timeout_sec` (default 300 seconds, 30 to 86,400; a project
  file may only lower it), then time out as denials. `garuda run --bg` is
  different: like every `garuda run`, it is denied at once.

Answer a parked request from any terminal or from the dashboard's Approvals
page:

```bash
garuda approvals list SESSION_ID
garuda approvals answer SESSION_ID APPROVAL_ID --allow
garuda approvals answer SESSION_ID APPROVAL_ID --deny --digest DIGEST
```

The first answer wins and is recorded once. An answer is bound to that exact
request (`--digest` refuses unless the pending request still has that digest):
a replayed, edited, expired or late answer counts as a denial, and so does a
change in the permission ceiling after the request.

### Sign off between steps

A flow with a [sign-off step](defining-flows.md#sign-off-steps) (behind
`approvals.signoff_steps: true` in your user `garuda.yaml`, off by default)
stops with `flow.signoff_wait` and waits for you. This is a different kind of
approval from the tool-call requests above: it approves an artifact (for
example the plan), not a tool call. The packaged
[`gated-build`](starters.md#gated-build) flow uses one to let you approve the
plan before any code is written.

```bash
garuda flow signoff latest                                   # the artifact, its sha256, the commands
garuda flow signoff latest --approve --digest SHA256
garuda flow signoff latest --reject --note "Keep the old flag working"
garuda flow resume latest
```

`flow signoff` exits 0 when it recorded your answer, and 2 when it refused:
`signoff.not_pending`, `signoff.stale` (the artifact changed since you looked),
`signoff.expired` (past `timeout_min`), `signoff.already_decided` or
`signoff.note_invalid`. Your answer takes effect at the next `flow resume`.
An approval lets the flow go on. A rejection with a note runs the producing
step again with your note fenced, and then asks you again for its new artifact.
A rejection without a note, or with no rounds left, stops the flow with
`flow.signoff_rejected`. `flow show` lists the pending sign-off and each
answer with who, when and the digest. The dashboard cannot answer a sign-off
yet.

## Get told when a flow stops or waits

A long flow can finish, fail or sit on a usage-limit pause or a parked approval
while nobody is looking. Add a `notify` entry to your **global** settings file
(`~/.agent/settings.yaml`) and Garuda sends one message per event:

```yaml title="~/.agent/settings.yaml"
notify:
  command: [notify-send, Garuda]           # a desktop notification
  webhook: https://ntfy.sh/my-garuda-topic # or any JSON webhook
  timeout_sec: 10
```

Check it with a test event, then run flows as usual:

```bash
garuda notify test
garuda flow run plan-build-review -t "add a health check endpoint"
```

`garuda notify test` prints one line per sink (`command: ok`,
`webhook: failed: ...`) and exits 0 when every sink worked, 1 when one failed
and 2 when `notify` is not set or invalid. `garuda doctor` says whether notify
is configured (`notify.configured` or `notify.off`), naming sinks only.

| Event | Sent when | `stop_code` |
|---|---|---|
| `flow.finished` | The flow completed (for a checked flow, after its checks passed). | none |
| `flow.stopped` | The flow stopped or failed, or was interrupted (Ctrl-C, SIGTERM). | The stop code, for example `flow.step_failed` or `flow.interrupted` |
| `flow.quarantined` | The flow was quarantined (a cleanup or evidence it could not prove). | The stop code, when one was recorded |
| `flow.quota_wait` | A step hit its usage limit and the flow paused until the reset. | `flow.quota_wait` |
| `flow.infra_wait` | A step of a flow with `infra_wait: true` failed on a network, provider or harness-crash error and the flow paused for its backoff (or its wait budget ran out). | `flow.infra_wait` |
| `flow.signoff_wait` | The flow waits for you to sign off on an artifact (`garuda flow signoff`). | `flow.signoff_wait` |
| `flow.approval_parked` | A flow step parked an approval and waits for an answer. | none |

[Triggers](../features/triggers.md#when-something-goes-wrong) send their own `trigger.*`
events to the same place, for a run that could not start.

Every payload is the same JSON, built from identifiers only. It never carries
the task, agent text, stop messages or file contents:

```json
{"version": 1, "event": "flow.stopped", "flow_id": "7c41d0aa-...", "flow_name": "plan-build-review",
 "step": "build", "attempt": 1, "stop_code": "flow.step_failed", "flow_state": "stopped",
 "at": "2026-12-11T10:02:07+00:00", "started_at": "2026-12-11T09:40:12+00:00",
 "show": "garuda flow show 7c41d0aa-..."}
```

??? note "How notifications behave"

    - **Once per event.** Each event is recorded under the flow session
      (`flow/notify/`) before it is sent, keyed by flow, event, step, attempt and
      stop code (the approval id for `flow.approval_parked`). A `flow resume` or a
      restart that ends in the same state sends nothing again; a resumed step that
      stops again is a new attempt and is sent. A resume that is refused (for
      example `flow.resume_quota_wait`) changes nothing and sends nothing.
    - **Never in the flow's way.** Delivery runs beside the flow with
      `timeout_sec` per sink. A failing or slow sink is recorded in that file as
      `ok: false` with a short error and is not retried; the flow's result is the
      same as without notify.
    - **Same everywhere.** `flow run`, `flow resume`, checked (`--check`) flows and
      dashboard-started flows all notify, because they share one flow engine.
    - **Waiting for a person.** Stop codes that mean the flow waits
      (`flow.quota_wait`, `flow.infra_wait` and `flow.signoff_wait`) are sent as their own event instead of `flow.stopped`; a
      later waiting stop is added to that list (`WAITING_STOPS` in
      `garuda/flows/notify.py`) and nothing else changes.

??? question "Not in this version"

    - No retry of a failed delivery, no per-event filter and no per-sink templates
      (for example ntfy titles or priorities).
    - Nothing for plain `garuda run`, chat or background role runs, or for
      approvals parked by `parallel:` members and delegate workers (they are not
      linked to a flow step).
    - Nothing for a flow whose owner died and was later marked by
      `garuda runtime recover` or the background worker: nothing is running then
      to send it.
    - No dashboard settings for notify, and no answering an approval from the
      notification.

## Watch in the dashboard

```bash
garuda web --allow-workspace . --max-permission auto
```

The dashboard's **Flows** page, under **Start**, lists your flows and starts one
(on Linux). **Activity** lists every run; open a flow there to follow each step
live, see its [picture](../guides/web-dashboard.md#the-flow-picture), answer its
approvals and resume a stopped dashboard flow. A flow
started from the dashboard is resumed only from the dashboard. Flows with
`isolation: worktree` cannot start there. Flows with a delegate step need
`approvals.owned_delegate`, and flows with a parallel group or `on_result`, or
checked flows with `retries`, need `approvals.owned_shapes`
([approvals settings](../reference/configuration.md#approvals)). A flow with a
sign-off step or a check step cannot start there. In each of these cases the
page offers the `garuda flow run` command instead. A flow's page shows a delegate attempt's lead, worker and
citer roles, each round's workers with their status and reason, the lead's
sessions and the citation pass. See
[Web dashboard → Flows](../guides/web-dashboard.md#flows).

## Stop a flow

Press ++ctrl+c++ in the terminal running `garuda flow run`, or send it SIGTERM.

```text title="What you should see"
Error: flow.interrupted: …
```

The command exits 130 after Ctrl-C and 143 after SIGTERM, and
`garuda flow show latest` says whether the flow is `stopped` (resumable) or
`quarantined`.

- A **checked** flow cancels the step, proves its worker tree closed, records
  a settled `flow.interrupted` stop and exits 143 on SIGTERM.
  `garuda flow resume` reruns that step.
- A flow **without checks** closes the step's harness and scans for any
  process still carrying the run's token. If none is left, it records a
  settled `flow.interrupted` stop and `garuda flow resume` reruns the step.
  Otherwise (or for a Docker or native step) the step is quarantined with a
  reason that says what is uncertain; inspect the workspace and start a new
  flow ([details](recovery.md#interruptions-and-quarantine)). An interruption
  between two steps leaves nothing quarantined.
- A flow started from the dashboard stops when the dashboard stops; resume
  it from its page there.

`garuda sessions cancel FLOW_ID` (or `garuda recovery cancel FLOW_ID`) revokes
a pending quota-recovery continuation of a stopped flow.

## With the native harness

Native steps run, show, export and resume like external ones. Their measure
counts model calls as `turns`, and a native step's transcript (messages and tool output) is never exported; it
contributes its record and usage only. Native permission rules decide what a
native step may do; `approvals.allow` does not apply. See
[The native harness](../harness/index.md).

## Keep the machine awake

A laptop that sleeps mid-flow breaks network turns, and a step can stop on wake.
To prevent that, turn on `flows.keep_awake` in `~/.agent/settings.yaml`:

```yaml title="~/.agent/settings.yaml"
flows:
  keep_awake: true
```

```bash
garuda doctor   # · keep_awake.available: sleep inhibitor caffeinate found; flows.keep_awake is on
garuda flow run plan-build-review -t "Add a --dry-run flag"
```

??? note "How keep-awake works"

    - **What holds it.** Every flow run and resume holds one inhibitor for its
      process, including a resume that re-runs an interrupted check phase. That
      covers `flow run`, `flow resume`, the dashboard's flows and
      background worker, SDK flows, and a scheduled quota recovery's resume. The
      checked worker is a child of the flow process, so the parent's hold covers
      it. Several flows in one process share one inhibitor.
    - **Usage-limit waits hold it too.** A checked flow that waits out a Claude
      usage limit in its own process keeps the machine awake until the reset, because
      the auto-resume timer only fires on an awake machine. A flow with `infra_wait`
      that waits out a network, provider or harness failure holds it the same way.
    - **Which tool.** On macOS, `caffeinate -i -w PID`. On Linux, `systemd-inhibit
      --what=idle:sleep --mode=block` around a shell loop that ends when the flow
      process ends. Other systems have no inhibitor. A missing tool is one info
      line on stderr, never a failure.
    - **Release.** The inhibitor stops when the flow finishes, stops, fails, or is
      cancelled with Ctrl-C or SIGTERM. If Garuda is killed hard, `caffeinate -w`
      ends with the process; on Linux, the watcher loop ends within about five
      seconds.
    - **Not a guarantee.** Closing a laptop lid still sleeps it on most systems,
      and some Linux systems refuse a `sleep` lock to an ordinary user. An
      inhibitor that exits early (refused, or killed from outside) is noticed when
      the next flow in the same process starts: one info line, and a fresh one is
      started. A flow already running is not re-covered until then.
    - **Sleep and time limits.** Step deadlines, silence limits and long-step
      `max_hours`/`session_hours` are measured on the monotonic clock within one
      process, which does not advance during sleep on Linux or macOS. A resume
      starts a new attempt with fresh limits. Wall-clock times that can lapse during
      sleep are, by design: a usage-limit reset time, a workspace lease's expiry
      and an approval's expiry.

??? question "Not covered yet"

    - The scheduled quota-recovery timer between its ticks, because no flow process
      is alive then.
    - Plain `garuda run` and chat sessions.
    - Lid-close handling and detecting a suspend gap after wake.
    - A per-project or per-flow setting.
    - Watching a running inhibitor: one that exits early is only noticed when the
      next flow in the same process starts.

## Stop a step's leftover processes

A step can start a process that outlives it, such as a dev server or a file
watcher started in its own session. On Linux, a checked flow proves the
worker's whole tree closed. Elsewhere (macOS, or an unchecked run) such a
process can keep editing the workspace after its step ends. To stop it, turn on
`runtime.tree_cleanup` in `~/.agent/settings.yaml`:

```yaml title="~/.agent/settings.yaml"
runtime:
  tree_cleanup: true
```

```bash
garuda flow run plan-build-review -t "Add a --dry-run flag"
garuda doctor   # ! tree_cleanup.survivor: pid 4242 left by step session 1a2b3c4d is still running
```

??? note "How it works when an ACP step or session closes"

    - **Walk.** Garuda reads the process table and follows parent pids down from
      the harness process it launched (and the members of its process group).
    - **Freeze.** It sends SIGSTOP to every process it finds, then reads the table
      again, up to three passes, until no new process appears, so nothing new can
      start. A tree still growing after the last pass is marked `settled: false`.
    - **Kill.** Each frozen process outside the harness's process group gets
      SIGKILL. The group itself is resumed with SIGTERM pending and then closed by
      the usual SIGTERM, grace period, SIGKILL path.
    - **Confirm.** Garuda waits up to two seconds for each killed process to be
      gone; one still alive is a survivor.
    - **Identity.** Every process is identified by pid plus start time. A pid
      that now names another process is never signalled (`reused`). A process
      whose identity cannot be read is never signalled and never counted as gone
      (`unreadable`); it is reported as a survivor. If the harness pid itself now
      names another process, nothing is signalled and the report has an `error`.
      A member of the harness's own group whose identity cannot be read is left to
      the group's usual close path instead.
    - **Left frozen.** A process whose identity becomes unreadable between the
      freeze and the kill, and a survivor that SIGKILL could not remove, stay
      stopped (SIGSTOP); `garuda doctor` lists them, and you can inspect them with
      `ps` and resume (`kill -CONT`) or kill them yourself.
    - **Reports.** The step receipt gets a `tree_cleanup` record (`stopped`,
      `survivors`, `unreadable`, `reused`, `settled`, `error`) when anything was
      found. Survivors are also recorded for `garuda doctor`, which re-checks each
      one by identity and warns with `tree_cleanup.survivor` or
      `tree_cleanup.unreadable`; a gone or reused pid is not reported.
    - **A guardrail, not proof.** Survivors do not fail the step. Checked-flow
      closure and crash continuation still require the Linux subreaper evidence or
      quarantine; this setting does not change them.

??? question "Not covered yet"

    - A process already reparented away from the tree before the step ended (for
      example `nohup cmd &` from a shell that has since exited) is not found by a
      parent-pid walk.
    - Docker-confined ACP steps: the walk sees only the Docker client.
    - Native tools, consult hosts, the checked worker's own supervisor, and
      `garuda runtime recover`.
    - Automatic pruning of survivor records (a later close of the same session
      drops entries that are gone), and any doctor action that stops survivors.
    - Verification on a real macOS host; the tests run on Linux.

## Limits and gotchas

!!! tip "There is no detach option"
    Keep the terminal open, or run inside tmux
    ([Run it under tmux](long-running-steps.md#run-it-under-tmux)).

!!! warning "One editing run per checkout"
    A flow holds the workspace lease while it runs; another editing run in the
    same checkout is refused. Use `isolation: worktree` to keep your checkout
    free.

!!! note "`flow show` is always safe"
    `flow show` reads a flow's records without their lock and repairs nothing;
    it never changes a flow.

## See also

- How it works: [How a flow runs, step by step](../how-it-works/flow-engine.md).
- [CLI reference](../reference/cli.md#garuda-flow-run): `flow run`,
  [`flow show`](../reference/cli.md#garuda-flow-show),
  [`flow export`](../reference/cli.md#garuda-flow-export),
  [`flow resume`](../reference/cli.md#garuda-flow-resume) and
  [`approvals`](../reference/cli.md#garuda-approvals-list).
- [`approvals`](../reference/configuration.md#approvals) in the Configuration
  reference.
- [Answer an approval from another terminal or the browser](../use-cases/parallel.md#answer-an-approval-from-another-terminal-or-the-browser).
- [Recovery](recovery.md) and [Troubleshooting](../reference/troubleshooting.md#flow-resume-and-recovery).
- [`notify`](../reference/configuration.md#notify-in-settingsyaml) and
  [`garuda notify test`](../reference/cli.md#garuda-notify-test).

## Next steps

<div class="grid cards" markdown>

-   :material-lifebuoy: **Recovery**

    ---

    What each stop code means and whether you can resume.

    [:octicons-arrow-right-24: Recover a flow](recovery.md)

-   :material-clock-outline: **Long-running steps**

    ---

    Deadlines, silence limits and steps that work for hours.

    [:octicons-arrow-right-24: Set limits](long-running-steps.md)

-   :material-check-decagram: **Checked flows**

    ---

    Let your tests decide whether the result is verified.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-source-pull: **Publish a pull request**

    ---

    Push an approved flow and follow its pull request.

    [:octicons-arrow-right-24: Publish](publish-and-follow.md)

</div>
