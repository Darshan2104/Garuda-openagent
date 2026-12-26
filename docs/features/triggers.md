# Triggers

Run a flow by itself at a time you choose, with a history, limits and a message when it could not start.

A trigger says "when this happens, run this flow". You write it once in your
own settings file, turn triggers on, and Garuda starts the flow with nobody
watching. Today a trigger can be a schedule: a time of day, or every few hours.

```mermaid
flowchart LR
  timer["Timer<br/>(every minute)"] --> due{"Something due?"}
  due -->|"no"| stop["Exits"]
  due -->|"yes"| claim["Event written down once"]
  claim --> limits{"Limits allow it?"}
  limits -->|"no"| skipped["Recorded as skipped,<br/>with the reason"]
  limits -->|"yes"| flow["garuda flow run<br/>in its own process"]
  flow --> history["Result in the history"]
  click flow "../../workflows/run-watch-resume/" "Run, watch and resume flows"
```

## When to use it

- A nightly review of yesterday's commits.
- A dependency check every Monday morning.
- Any flow you now start from your own cron line, but want to see in one place
  and never have running twice.

To continue a flow that stopped at a usage limit, use
[scheduled recovery](scheduled-recovery.md) instead. In CI, call the CLI:
see [CI and scripts](ci-and-scripts.md).

## Before you start

- A flow that works when you run it yourself with `garuda flow run`. See
  [Your first flow](../workflows/first-flow.md).
- Harnesses logged in for your user. The timer starts with a small
  environment: it keeps `PATH`, `HOME`, `USER`, `LANG` and Garuda's own folder
  settings from the shell where you ran `enable`, and **no API keys**. Steps that
  need a provider API key from your shell will not find it.
- Linux with a user crontab, or macOS.

## Quick example

Add a trigger to your **own** settings file:

```yaml title="~/.agent/settings.yaml"
triggers:
  nightly-audit:
    on: {schedule: {at: "09:00", days: [mon, tue, wed, thu, fri]}}
    flow: dual-review
    task: "Review yesterday's commits for bugs. Do not change files."
    workspace: ~/code/my-app
    isolation: worktree
```

Look at it, then turn triggers on:

```bash
garuda triggers test nightly-audit     # shows what would run, starts nothing
garuda triggers enable                 # installs the timer
garuda triggers list
```

```text title="What you should see"
triggers: on (cron); last tick 2026-12-26 08:41
nightly-audit: at 09:00 mon, tue, wed, thu, fri; flow dual-review
  next run: 2026-12-28 09:00
```

After a run, `garuda triggers history nightly-audit` lists it with its flow id,
and `garuda flow show FLOW_ID` says which trigger started the flow.

!!! note "Nothing runs until you turn it on"
    Writing a trigger does nothing by itself. `garuda triggers enable` turns on
    all of them, and only from that moment: a time that has already passed today
    does not run. `garuda triggers disable` turns all of them off.

## Settings

| Key | Meaning |
|---|---|
| `on` | What starts it. One source: `schedule` |
| `flow` | The flow's name, as `garuda flow list` shows it in that folder |
| `task` | The task the flow gets |
| `workspace` | The folder it runs in: a full path, or one that starts with `~/` |
| `isolation` | `shared` or `worktree`, as for `garuda flow run`. Left out: the flow's own setting |
| `overlap` | What to do when the last run has not ended. `skip` (default) skips the new one; `queue_one` lets one wait |
| `daily_limit` | The most runs in any 24 hours, 1 to 1000. Default 24 |

Under `on.schedule`, set `at` or `every`:

| Key | Meaning |
|---|---|
| `at` | A 24-hour time in quotes, such as `"09:00"`, in the computer's own time zone |
| `days` | With `at`: a list from `mon` to `sun`. Left out: every day |
| `every` | A time between runs from `5m` to `7d`, such as `30m`, `6h` or `1d`. It counts real time on a fixed grid (for `6h`: 00:00, 06:00, 12:00 and 18:00 UTC) |
| `missed` | `skip` (default) or `run_once`: see [When the computer was asleep](#when-the-computer-was-asleep) |

Trigger names use lower-case letters, digits, `-` and `_`. One mistake anywhere
in the block refuses the whole block: nothing starts until you fix it, and
`garuda doctor` names the problem.

## Commands

| Command | Does |
|---|---|
| `garuda triggers enable` | Turns triggers on. Uses a LaunchAgent on macOS and your user crontab elsewhere; `--backend cron` or `--backend launchd` chooses. Run it again to repair the timer or after you moved Garuda |
| `garuda triggers list` | Each trigger, its next run and its last result. `--json` for scripts |
| `garuda triggers test NAME` | Shows the exact command, and checks that the folder, flow and roles exist. Starts nothing |
| `garuda triggers run NAME` | Starts it now, under the same limits |
| `garuda triggers history NAME` | Its events, newest first, skipped ones too |
| `garuda triggers pause NAME` | Stops one trigger from starting runs |
| `garuda triggers resume NAME` | Turns it on again from now on; what came up in between is not run |
| `garuda triggers disable` | Turns all triggers off and removes the timer |
| `garuda triggers tick` | One look for due triggers: what the timer runs |

A run that already started goes on after `pause` and `disable`. To stop it,
stop its flow.

## What each result means

| State | Meaning |
|---|---|
| `queued` | Written down, not started yet |
| `starting`, `running` | Its flow process is starting, or runs |
| `completed` | The flow finished |
| `waiting` | The flow stopped for a person (a sign-off) or a usage limit. Continue it with `garuda flow resume` |
| `stopped` | The flow stopped; the code says why |
| `start_failed` | The flow could not start, for example because the folder is gone |
| `uncertain` | The flow's process ended (a crash, a power cut) and nothing says how the flow went. Look at the flow and the folder yourself |
| `skipped` | It did not run; the code says why: `missed`, `overlap`, `daily_limit`, `paused`, `disabled`, `changed` (you edited its `on` while it waited), `removed` |

**The same event never starts two flows.** Garuda writes the event down before
it starts anything. If the computer crashes and Garuda cannot prove what
happened, the event is `uncertain` and is **not** started again.

A trigger never approves anything. A flow that needs a person waits or is
refused, as in any run without a terminal.

## When the computer was asleep

A run found more than five minutes late was missed. Garuda records it as skipped
and waits for the next time. With `missed: run_once` it catches up with one
run, however many were missed:

```yaml
on: {schedule: {at: "09:00", missed: run_once}}
```

Daylight saving: a time that the clock skips runs once, an hour later. A time
that comes twice runs once, the first time.

## When something goes wrong

After three failures in a row (`stopped`, `start_failed` or `uncertain`) a
trigger pauses itself. Fix the cause, then `garuda triggers resume NAME`.

With [`notify`](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits)
set up, you get a message for:

| Event | Sent when |
|---|---|
| `trigger.start_failed` | A run could not start |
| `trigger.uncertain` | Nobody can say how a run ended |
| `trigger.paused` | A trigger paused itself |
| `trigger.held` | A trigger's record cannot be read or written, so it starts nothing |
| `trigger.settings_invalid` | The `triggers` block has a mistake, so nothing starts |

The message also has `trigger` (the name) and `trigger_event` (the event's id).
How a flow that did start ended is sent as the usual flow events.

`garuda doctor` checks that the timer is installed and really runs, and lists
paused triggers and uncertain runs.

## Limits and gotchas

!!! warning "Only your own settings file counts"
    A `triggers` block in a project's `.agent/settings.yaml` never creates a
    trigger, so cloning a repository cannot schedule work on your computer. In
    such a folder `garuda triggers` refuses with `triggers.project_file`, and
    `garuda doctor` reports it.

- The computer must be on and awake. On macOS you must also be logged in.
- On macOS, a background program may not read `~/Desktop`, `~/Documents` or
  `~/Downloads` until you allow it in System Settings. Keep the folder a trigger
  uses somewhere else, such as `~/code`.
- The timer looks once a minute, so a run can start up to a minute late.
- A renamed trigger is a new trigger. The old name keeps its history, and a run
  that is still going is followed to its end.
- `garuda recovery` and triggers are separate. Turning one on or off does not
  change the other.
- No cron expressions and no dashboard page in this version.

??? note "Where the records are"

    In `triggers/` beside your `settings.yaml` (normally `~/.agent/triggers`),
    readable by you only: `triggers.sh` and `triggers.log` (the timer), and for
    each trigger `triggers/NAME/state.json` and one log for each run. The last
    100 runs and the last 100 skipped events are kept. `GARUDA_TRIGGERS_ROOT`
    moves the folder; set it before `enable`.

    A record that Garuda cannot read holds its trigger: nothing of it starts,
    because the record may say that something already ran. Look at the file, then
    move it away to start that trigger afresh.

## Next steps

<div class="grid cards" markdown>

-   :material-eye-outline: **Watch a run**

    ---

    Follow, resume and stop the flow a trigger started.

    [:octicons-arrow-right-24: Run, watch and resume](../workflows/run-watch-resume.md)

-   :material-clock-check-outline: **Scheduled recovery**

    ---

    Let a flow continue by itself after a usage limit resets.

    [:octicons-arrow-right-24: Turn it on](scheduled-recovery.md)

</div>
