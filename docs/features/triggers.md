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

## GitHub pull requests and issues

Start a flow when somebody you name opens, updates or labels a pull request or
an issue. Garuda asks GitHub about once a minute through the
[GitHub CLI](https://cli.github.com) (`gh`), with the login you already have.
It needs no public address, and it stores no token.

```yaml title="~/.agent/settings.yaml"
triggers:
  review-prs:
    on:
      github:
        repo: owner/name
        event: pull_request.opened
        authors: [alice, bob]
    flow: dual-review
    task: "Review this pull request."
    workspace: ~/code/name
    overlap: queue_one
```

`workspace` is your clone of that repository. Run `gh auth status` once to see
that `gh` is logged in. The timer has no variables from your shell, so a login
that is only in `GH_TOKEN` does not work here.

| Key under `on.github` | Meaning |
|---|---|
| `repo` | `owner/name` on github.com |
| `event` | `pull_request.opened`, `pull_request.updated` (new commits), `pull_request.labeled`, `issue.opened` or `issue.labeled` |
| `authors` | Required. The GitHub logins whose pull requests or issues may start the flow. An app is written with its ending, such as `"dependabot[bot]"` |
| `label` | The label to wait for. Required for the two `labeled` events, and only used there |
| `forks` | `true` also accepts pull requests from forks, in Docker only. Default `false`. See [Pull requests from forks](#pull-requests-from-forks) |

### What starts a run

- **The first look only records what is there.** Turning a trigger on never
  starts work for an old pull request, issue or label. For `updated`, a
  repository with hundreds of open pull requests takes a few minutes to record;
  `garuda triggers list` says so until it is done.
- **One run for each event.** For `updated` that is one run for each new last
  commit: several pushes between two looks count as one. Adding a label again
  after it was taken off is a new event.
- **Comments never start a flow**, and Garuda posts nothing back to GitHub.
- `garuda triggers run` does not work for these triggers, because there is no
  pull request or issue to run on.

An event that does not start a flow is still in `garuda triggers history`, as
`skipped`, with one of these codes:

| Code | Why |
|---|---|
| `author_not_listed` | The author of the pull request or issue is not in `authors` |
| `fork` | It comes from a fork, and `forks` is not `true` |
| `label_removed` | The label was taken off again before Garuda looked |
| `closed` | It was closed before Garuda looked |
| `reopened` | An old pull request was opened again. Its next new commit starts a run |
| `too_many_labels` | One pull request or issue got over 100 labels between two looks |

The usual limits count too: with `overlap: skip`, a second pull request that
comes while a flow still runs is skipped for good. `queue_one` lets one wait.

### Which files the flow sees

For a pull request, Garuda fetches the exact commit of the event into its own
Git worktree and runs the flow there. Your checkout, your branches and your
uncommitted changes stay as they are. Leave `isolation` out: the pull request
already has a folder of its own. For an issue, the flow runs in `workspace`, or
in a worktree of it with `isolation: worktree`.

- The flow, the roles and the checks come from **your** files: your user
  `garuda.yaml` and the one in your clone. A `garuda.yaml` in the pull request
  is not used.
- Garuda runs no Git hook while it fetches and checks out, and no filter such as
  Git LFS, so LFS files stay small pointer files. Submodules are not fetched.
- The title, text, author and address of the event reach the flow as data inside
  a fence, marked as untrusted, cut to 16,000 characters and with secrets taken
  out. They also name the commit the pull request is compared with, so an agent
  can run `git diff BASE...HEAD`.

**Cleanup.** The folders are in `worktrees/` beside your `settings.yaml`. Each
new checkout removes those of the same clone that are older than 7 days, are not
in use and have no changes. One with changes in it stays until you remove it:
`git worktree list` in your clone shows it, and `git worktree remove PATH`
removes it.

!!! warning "The people in `authors` can run code on your computer"
    A flow that tests or builds a pull request runs that pull request's code as
    you. A coding agent may also read settings and instructions from its files.
    The fence helps a model to see what is data; it does not stop a
    determined author. List only people you would give this computer to. Anyone who
    can push to an author's branch counts as that author.

### Pull requests from forks

With `forks: true` a pull request from a fork may start the flow, if its author
is in `authors` **and** the whole flow runs in Docker. Garuda checks this before
the first step and tries the Docker image. If anything would run on your computer,
nothing starts, and the history says `flow.docker_required` and names the step.

What runs in Docker is a read-only step on an external harness with an image. So:

- every role is read-only (`permissions: readonly` or `write_policy: no-edits`),
  runs on a harness such as Claude Code or Codex, and has no `fallback`;
- the harness has `confinement.image` in your user `garuda.yaml`: see
  [Read-only roles run in Docker](../workflows/roles.md#read-only-roles-run-in-docker);
- the flow has no `check`, `delegate` or `orchestrate` step.

A review flow such as `dual-review` can meet this. A flow that changes files
cannot. In the container the folder is not a working Git checkout, so the
agent sees the files and the text of the pull request but cannot run `git diff`.

### When the checkout fails

A run that cannot get its files is `start_failed`, and the reason has one of
these codes:

| Code | What to do |
|---|---|
| `pull.not_a_checkout` | Set `workspace` to the top folder of a Git clone |
| `pull.wrong_repository` | No remote of that clone is `repo`. Set `workspace` to the right clone, or add the remote |
| `pull.fetch_failed` | Git could not fetch the commit; the message says why. Try `gh auth status` |

### When GitHub does not answer

If GitHub asks Garuda to slow down, the trigger waits as long as GitHub says,
or a minute, then two, up to an hour. `garuda triggers list` shows it:

```text
  note: rate limited by GitHub until 10:40
```

Without a network, the last look is shown as a problem and the next minute tries
again. Nothing that happened in between is lost.

### Trigger or GitHub Action?

| | A trigger | The [GitHub Action](github-action.md) |
|---|---|---|
| Runs on | Your own computer, while it is awake | GitHub's computers, always |
| Uses | Your subscriptions, tools and any flow | A key you store in the repository |
| Starts from | Pull requests and issues of the authors you list | A label on an issue |
| Gives you | The flow's result in Garuda, on your computer | A reviewed pull request |
| Pick it for | Reviewing your team's pull requests with what you already pay for | Turning issues into pull requests for a whole team |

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
