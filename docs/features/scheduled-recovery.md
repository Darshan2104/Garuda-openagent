# Scheduled recovery

`garuda recovery` continues a flow that stopped because Codex or Claude Code
hit its usage limit. Once enabled, a check runs at minute 27 of every hour,
from your user crontab or (opt-in, macOS only) a LaunchAgent. When the limit
has reset, the check resumes the stopped step. Completed steps are not rerun.

!!! note "This is the only scheduler Garuda ships"
    Garuda has no general cron or timetable feature. `garuda recovery` only
    continues quota-stopped flows. To run a task or a flow on your own
    schedule, call the CLI from cron, CI or another job runner: see
    [CI and scripts](ci-and-scripts.md).

## When to use it

Use it when a sequential flow runs Codex or Claude Code steps on a subscription
login, and you want it to carry on after the limit resets, even when the
`garuda flow run` process that started it has exited.

## Quick example

Enable the schedule first, then start the flows it should cover:

```bash
garuda recovery enable
garuda flow run plan-build-review -t "Add bounded retry handling"
garuda recovery status
```

Only flows started **after** recovery was enabled are enrolled. Enabling it
does not adopt older half-finished flows.

## Commands

| Command | Does | Prints |
|---|---|---|
| `garuda recovery enable` | Records the current Python entry point and Codex executable, writes a private wrapper script and installs one cron entry `27 * * * *`. Unrelated cron entries are kept | JSON schedule record |
| `garuda recovery enable --backend launchd` | The same, as a per-user macOS LaunchAgent instead of cron | JSON schedule record |
| `garuda recovery status` | Persisted enablement, verified installation, tick health and every saved continuation. Runs nothing and probes no quota | JSON |
| `garuda recovery tick` | Runs one check now and continues at most one eligible flow | JSON |
| `garuda recovery cancel FLOW_ID` | Cancels one continuation that has not been dispatched yet. `garuda sessions cancel FLOW_ID` does the same | JSON |
| `garuda recovery disable` | Turns off automatic dispatch, then removes only Garuda's marked cron block (or its LaunchAgent). Does not stop a flow that is already running | JSON schedule record |

Every subcommand takes `--root PATH` to use another private store for that one
command. The default store is `quota-recovery/` beside your user
`settings.yaml` (normally `~/.agent/quota-recovery`). To move it for
enrollment as well, export `GARUDA_RECOVERY_ROOT` before you enable recovery and
before you start flows. The wrapper appends each tick's output to
`quota-recovery.log` in that store.

Exit codes: `0` on success; `2` when the store or the scheduler fails (for
example `Operation not permitted` from `crontab`); `3` from `tick` when a flow
is `blocked` or `uncertain` and needs you.

## Which flows are covered

A flow is enrolled only when all of these hold:

- it was started with `garuda flow run` after `garuda recovery enable`;
- it is sequential: no parallel groups and no step `retries`;
- it is not checked (`--check` or project `checks:`) and not started from the
  dashboard.

A flow that does not qualify shows recovery state `unsupported` with a reason in
`garuda flow show`. Standalone `garuda run` and `garuda chat` sessions are never
recovered. A checked flow waits out a Claude limit in its own `garuda flow run`
process instead.

## How a tick decides

**Codex.** The tick reads Codex's official read-only rate-limit interface. It
needs the host Codex ACP adapter 2.1.1 and a verified Codex CLI version
(`0.159.3` or `0.163.0`). It dispatches only when the account and version match
the ones recorded at enrollment and every reported window, the weekly one
included, is below its limit. A missing or unavailable reading leaves the flow
`waiting-for-quota` with a reason; later ticks try again.

**Claude Code.** Claude has no documented quota interface, so the tick never
checks Claude's quota and never sends a test prompt. It uses the reset time
Claude reported when the step stopped (`flow.quota_wait`) and resumes the step
two minutes after that reset. If Claude reported no usable reset time, the tick
retries after 1 hour, then 2, then 4, then every 8 hours.

Either way, one tick dispatches at most one flow. Quota is checked again just
before the step resumes. Workspace edits and completed step receipts are kept;
no transcript or shell action is replayed. A changed account, configuration,
workspace or receipt blocks the continuation instead of resuming it.

## Read the status

`garuda recovery status` prints three parts:

```json
{
  "schedule": {"enabled": true, "schedule": "27 * * * *", "installed": true,
               "job_count": 1, "reason": null, "codex_executable": "/usr/local/bin/codex",
               "script_path": "…/quota-recovery.sh", "log_path": "…/quota-recovery.log",
               "version": 1},
  "tick_health": {"state": "zero-pending", "last_attempt": {"tick_id": "…"},
                  "last_result": {"outcome": "zero-pending", "pending": 0, "dispatches": 0},
                  "last_dispatch": null, "attempts": 12, "dispatches": 1},
  "flows": [{"flow_session": "…", "state": "waiting-for-quota", "reason": "…",
             "next_check": 1800003600.0, "pending_step": "build"}]
}
```

- `schedule.enabled` is what you asked for. `schedule.installed` is whether
  the cron entry (or LaunchAgent) and the owner-only wrapper actually match.
  When they don't, `reason` says why.
- `tick_health.state` says whether ticks really ran: `never-ran`, `running`,
  `uncertain` (the last attempt recorded no result), or the last outcome:
  `disabled`, `zero-pending`, `probe-unavailable`, `quota-waiting`,
  `dispatch-in-progress`, `dispatched`, `attention` or `failed`. An unreadable
  health file shows `unknown` with a reason.
- Each entry in `flows` has `flow_session`, `state`, `reason`, `next_check`,
  `reset_at`, `pending_step`, `dispatches` and `updated_at`; Claude entries also
  have `quota_source: claude` and `rate_limit_type`.

`garuda flow show FLOW_ID` prints the same recovery state for one flow.

## macOS LaunchAgent

```bash
garuda recovery disable
garuda recovery enable --backend launchd
garuda recovery status
```

Disable the other backend first: switching needs the previous backend's
verified removal. The LaunchAgent is a `0600` plist under
`~/Library/LaunchAgents` with a label derived from the store path. It runs at
minute 27 of each hour and calls the same wrapper. Off macOS,
`--backend launchd` is refused. No catch-up after sleep or logout is promised;
check the recorded tick times.

## Limits and gotchas

- Cron runs only while the machine is awake. A missed check is not caught up.
- The wrapper uses the absolute Python and Codex paths found at `enable`. If
  you move or delete that virtual environment, reinstall Garuda and run
  `garuda recovery enable` again.
- `enable` needs a Codex executable on `PATH` unless none of your roles
  (fallbacks included) uses Codex.
- Without recovery, `garuda flow resume FLOW_ID` continues a stopped flow
  whenever you choose. Before a Claude reset it refuses with `flow.quota_wait`.

## See also

- How it works: [How quota recovery works](../how-it-works/quota-recovery.md).
- [Recovery after a stop](../workflows/recovery.md#automatic-quota-recovery): resuming flows by hand.
- [Run, watch and resume flows](../workflows/run-watch-resume.md).
- [CLI reference: quota recovery](../reference/cli.md#quota-recovery).
- [Tutorial: continue quota-stopped flows](../use-cases/automate.md#continue-quota-stopped-codex-and-claude-flows).
- [CI and scripts](ci-and-scripts.md): run Garuda on your own schedule.
