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

## Start a flow from a webhook

Any service that can send a web request (CI, a form, a monitoring alert, Zapier)
can start a flow. You run a small listener on your own computer; the
service sends it JSON.

```yaml title="~/.agent/settings.yaml"
triggers:
  ci-failed:
    on: {webhook: {when: {status: failed}}}
    flow: plan-build-review
    task: "Find out why this CI run failed and fix it."
    workspace: ~/code/my-app
    isolation: worktree
```

```bash
garuda triggers enable                # once, as for every trigger
garuda triggers webhook ci-failed     # prints the address, and makes the secret
garuda triggers serve                 # listens on 127.0.0.1, port 8775
```

Try it from the same computer, with the secret you were shown:

```bash
curl -X POST http://127.0.0.1:8775/hooks/ci-failed \
  -H "Authorization: Bearer $SECRET" -H "Content-Type: application/json" \
  -d '{"status": "failed", "run": 7}'
```

```text title="What you should see"
{"status": "queued", "event": "fef688bd62022488"}
```

`when` is optional. Each field must be at the top level of the JSON and have
exactly that value and type: `1` is not `"1"`. A request that does not match is
answered with `ignored` and starts nothing. `on: {webhook: {}}` takes every request.

The JSON reaches the flow after your task, marked as data from outside, cut to
16,000 characters and with known kinds of secrets removed. It cannot choose the
flow, the folder, the model or the permissions.

### The secret

Each trigger has its own random secret. It is shown **once**, when it is made, and
kept in `triggers/webhook/secrets.json`, which only you can read. Never write it in
`settings.yaml`: Garuda refuses it there. A sender proves itself in one of two ways:

- `Authorization: Bearer SECRET`, or
- `X-Hub-Signature-256: sha256=...`, the HMAC-SHA256 of the body. GitHub does this
  by itself when you give it the secret.

Lost it, or did it leak? Make a new one. The old one stops working at once, also in a
listener that is running, so give the new one to the service straight away:

```bash
garuda triggers webhook ci-failed --new-secret
```

### Reach it from the internet

The listener refuses any address that is not local, so nobody outside can reach it
until you open a tunnel. With [Tailscale Funnel](https://tailscale.com/kb/1223/funnel),
which gives you an HTTPS address:

```bash
tailscale funnel --bg 8775
```

The address for the service is then
`https://YOUR-COMPUTER.YOUR-TAILNET.ts.net/hooks/ci-failed`. A Cloudflare tunnel to
`http://127.0.0.1:8775` works in the same way.

!!! warning "Open the tunnel to this port only"
    Never point a public tunnel at `garuda web` or `garuda serve`. Use an HTTPS
    address, because a bearer secret can be read on plain HTTP.

On GitHub, open **Settings → Webhooks → Add webhook**, paste the address and the
secret, and choose the content type `application/json`. GitHub's first `ping` gets
`ignored`: the secret works.

### What the service is told

| Answer | Meaning |
|---|---|
| `202` | The event is on disk. `event` is its id in `garuda triggers history`; the flow runs separately. `skipped` instead of `queued`: the trigger is paused or its last run has not ended |
| `200` `repeat` | This event came before; `event` is the first one's id. Nothing new starts |
| `200` `ignored` | It does not match `when`, or it is a GitHub ping |
| `401` | No such webhook, or a wrong secret. The answer is the same for both, so nobody can guess your trigger names |
| `400`, `404`, `405`, `408`, `411`, `413`, `415`, `431` | Not a complete JSON `POST` with a `Content-Length`, or a body over 1 MiB |
| `403` | It came from a page in a browser |
| `429` | More than 60 requests in a minute for this trigger, refused ones counted too. Requests without the secret have a count of their own and never use up the sender's |
| `503` | Not stored: triggers are off, your settings have a mistake, or the disk is full. Send it again |

**The same event sent twice starts one flow.** Garuda knows an event by
the `X-GitHub-Delivery` or `Idempotency-Key` header. Without one, the same body
within ten minutes is a repeat.

### Keep the listener running

`garuda triggers enable` does not start the listener. Let your system do it. Use the
full path that `command -v garuda` prints, and a `PATH` that has your harnesses.

=== "Linux (systemd)"

    ```ini title="~/.config/systemd/user/garuda-webhooks.service"
    [Unit]
    Description=Garuda webhooks

    [Service]
    ExecStart=%h/.local/bin/garuda triggers serve
    Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin
    Restart=always
    RestartSec=5
    # Without this line, a restart also stops the flows the listener started.
    KillMode=process

    [Install]
    WantedBy=default.target
    ```

    ```bash
    systemctl --user daemon-reload
    systemctl --user enable --now garuda-webhooks
    loginctl enable-linger "$USER"      # keep it running when you log out
    journalctl --user -u garuda-webhooks
    ```

=== "macOS (LaunchAgent)"

    ```xml title="~/Library/LaunchAgents/local.garuda-webhooks.plist"
    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0">
    <dict>
      <key>Label</key><string>local.garuda-webhooks</string>
      <key>ProgramArguments</key>
      <array>
        <string>/Users/YOU/.local/bin/garuda</string>
        <string>triggers</string>
        <string>serve</string>
      </array>
      <key>EnvironmentVariables</key>
      <dict>
        <key>PATH</key><string>/Users/YOU/.local/bin:/opt/homebrew/bin:/usr/bin:/bin</string>
      </dict>
      <key>RunAtLoad</key><true/>
      <key>KeepAlive</key><true/>
      <key>StandardOutPath</key><string>/Users/YOU/Library/Logs/garuda-webhooks.log</string>
      <key>StandardErrorPath</key><string>/Users/YOU/Library/Logs/garuda-webhooks.log</string>
    </dict>
    </plist>
    ```

    ```bash
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.garuda-webhooks.plist
    ```

If you moved Garuda's folders with `GARUDA_*` settings, set the same ones there. A
flow that the listener started goes on when the listener stops or restarts.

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
