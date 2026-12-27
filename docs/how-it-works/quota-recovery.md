# How quota recovery works

When a Codex or Claude step stops because the account's usage limit is reached, Garuda records the stop, works out when the limit resets, and an hourly job continues the flow once it may.

```mermaid
flowchart TD
    limit["Step hits the<br/>usage limit"] -->|typed error| stop["Flow stops<br/>receipt written"]
    stop -->|recovery enabled| wait["Recorded as<br/>waiting-for-quota"]
    wait -->|every hour| tick["garuda recovery tick"]
    tick -->|limit not reset yet| wait
    tick -->|limit reset| check{"Anything changed<br/>while waiting?"}
    check -->|no| resume["Flow resumes<br/>from the pending step"]
    check -->|yes| blocked["Blocked<br/>needs a person"]
    click limit "../acp/" "How Garuda drives another harness over ACP"
    click stop "../../workflows/recovery/" "Recovery: usage limits"
    click tick "../../features/scheduled-recovery/" "Scheduled recovery"
    click resume "../flow-engine/#9-resume" "How a flow resumes"
```

## In one paragraph

A usage limit is not a failure of the work, so Garuda treats it as a pause. It records the stopped step, the time the limit resets, and fingerprints of the flow's records and the workspace. Once an hour a small scheduled job looks at the waiting flows. When a flow's limit has reset and nothing changed while it waited, the job continues that flow through the normal resume path, so finished steps are never run again. If the configuration, the account, the workspace or the records changed, the flow is blocked for a person to look at instead.

**In brief**

- The harness's usage-limit error is typed when it arrives (`harness.limit_reached`), with the reset time if the harness reported one.
- A Claude step that hits its limit stops the flow with `flow.quota_wait`. A Codex step stops with `flow.step_failed`, and Garuda then proves the exhaustion with Codex's own account read.
- `garuda recovery enable` installs one hourly entry (user crontab, or a macOS LaunchAgent) that runs `garuda recovery tick`. This is the only thing recovery schedules. Flows that start by themselves have a timer of their own ([Triggers](../features/triggers.md)).
- Each tick continues at most one waiting flow, through the normal flow resume path. Completed steps are not run again.
- If anything changed while the flow waited (configuration, account, workspace, receipts), the continuation is blocked rather than run.

## Terms used here

- **Flow session**: the session record of one `garuda flow run`. Its steps leave **receipts** and a **journal** (see [How a flow runs, step by step](flow-engine.md)).
- **Continuation**: a resume of a stopped flow from its last settled step.
- **Recovery store**: a private directory outside any workspace. By default it is `quota-recovery/` next to your global `settings.yaml` (so under `~/.agent/` or `~/.garuda/`); `GARUDA_RECOVERY_ROOT` overrides it.

## Step 1: the limit is detected

Garuda talks to Codex and Claude Code over ACP (see [How Garuda drives another harness over ACP](acp.md)). When the harness refuses a turn, it answers the `session/prompt` call with a JSON-RPC error. `remote_error` in `garuda/acp/protocol.py` turns that into an `AcpUsageLimitError` when any of these hold:

- Codex sends `codexErrorInfo: usageLimitExceeded`;
- Claude's ACP adapter sends `errorKind: rate_limit`, or its message starts with one of Claude Code's usage-limit phrasings (for example "You've hit your");
- the text says the usage limit is reached or the quota is exceeded, and it is not an operating-system disk quota (`EDQUOT`, "os error 122").

The error's message starts with `harness.limit_reached`. If the harness reported a reset, only three validated fields are kept: `status`, `resets_at` (epoch seconds, between 2020 and 2100) and `rate_limit_type` (which limit window was hit). Older Claude adapters send the reset only in their usage updates, not with the error; the adapter copies the latest reset it saw onto the error (`note_rate_limit`). No free text from the harness is used as a time.

The step's session then records `error_code` and `error_limit` (`garuda/interfaces/runtime_cli.py`).

## Step 2: the flow stops

The flow engine (`garuda/flows/engine.py`) reads the step session's cause. What happens next depends on the harness:

| Harness | Flow stop | How the reset is known |
| --- | --- | --- |
| Claude (`PAUSING_LIMIT_RUNTIMES`) | `flow.quota_wait` | the `resets_at` Claude reported, if any |
| Codex | `flow.step_failed` with a quota message | Codex's official account read, at the time of the stop |

Either way the stop is settled like any other: the step's receipt is written, and its process tree is closed. Steps that already finished keep their receipts.

## Step 3: the stop is recorded for recovery

Recovery is opt-in. A flow is enrolled only when recovery is enabled at the moment it starts. `FlowExecutionService` in `garuda/flows/service.py` then attaches a `FlowRecovery` to the runner, unless the flow is check-protected (`--check`) or has a parallel group, a delegate step, an orchestrate step, a sign-off step, a step with `retries`, or a branching step (`on_result` or a check step). Those flows get a recovery status of `unsupported` instead.

**Admission.** When an enrolled flow starts, `FlowRecovery.admit` in `garuda/flows/quota_recovery.py` records what the continuation must later match: a digest of the resolved configuration, the configuration source files, each role's resolved plan, and, if any role uses Codex, the Codex account digest and CLI version from its account read. A flow with no Codex or Claude role is marked `unsupported`.

**On the stop.** `FlowRecovery.stopped` decides whether the flow can wait:

- **Claude.** The stop must be a closed `flow.quota_wait` receipt of a Claude role whose cause is a typed limit. If the reported reset is in the future, the next check is that reset plus `CLAUDE_RESET_MARGIN_SEC` (120 seconds). If there is no reset, or it has already passed, Garuda backs off: 1 h, 2 h, 4 h, then 8 h between attempts, counted across consecutive such pauses.
- **Codex.** The stop must be a closed `flow.step_failed` receipt of a Codex role, its reason must match the quota pattern, and must not mention cancellation, permission, approval or an internal error. Garuda then runs Codex's read-only account check (`garuda/acp/limit_probe.py`, which calls only `account/read` and `account/rateLimits/read`). The flow waits only if that check proves a window is exhausted with a future reset, and the account and CLI version still match admission. The next check is the next hour at minute 27.

Before writing `waiting-for-quota`, Garuda takes two fingerprints: an **evidence digest** of the receipts, journal and continuation state (the journal must show an intent and a receipt for every step attempt), and a **workspace checkpoint** (directory identity plus a manifest of its content). Anything else ends as `blocked` with the reason.

The record is one JSON file per flow, `flow-<session>.json`, in the recovery store. A summary is also copied to the flow session's `quota_recovery` field, so `garuda flow show` and the dashboard can show it without probing anything. A Claude record has these fields, among others:

```json
{
  "version": 1,
  "flow_session": "<flow-session>",
  "state": "waiting-for-quota",
  "quota_source": "claude",
  "reset_at": 1795000000,
  "rate_limit_type": "<window>",
  "next_check": 1795000120,
  "pending_step": "build",
  "continuation_mode": "saved-flow-and-workspace-context"
}
```

## Step 4: the hourly tick

```bash
garuda recovery enable
garuda recovery status
```

`install` in `garuda/runtime/recovery_schedule.py` (the timer itself is the shared `garuda/runtime/user_timer.py`) writes three things into the recovery store: `settings.json`, an owner-only wrapper script `quota-recovery.sh`, and a log `quota-recovery.log`. The wrapper sets `umask 077`, keeps only `PATH`, `HOME`, `USER`, `LANG` and the `GARUDA_*` path overrides, and runs `python -m garuda.interfaces.main recovery tick --root <store>` with the absolute path of the current interpreter (a virtualenv's path is kept, not resolved away). Then it adds one block to your crontab, leaving the rest alone:

```text
# BEGIN garuda-quota-recovery
27 * * * * /home/you/.garuda/quota-recovery/quota-recovery.sh
# END garuda-quota-recovery
```

Recovery is first saved as disabled. It is switched on only after Garuda reads back the exact cron entry and checks the wrapper. `garuda recovery enable --backend launchd` does the same with a LaunchAgent plist in `~/Library/LaunchAgents` (`StartCalendarInterval` minute 27), on macOS only. Installing it does not promise the job runs while the machine sleeps; the tick's own health file is the evidence that it ran.

```mermaid
flowchart TD
    T["recovery tick"] -->|recovery enabled| R["Next waiting flow record"]
    R --> O{"Already dispatched<br/>and its owner died?"}
    O -->|yes| U["Mark uncertain,<br/>never replay"]
    O -->|no| Q{"May it continue?"}
    Q -->|"Claude: clock past next_check"| K["Claim the record"]
    Q -->|"Codex: account read shows quota"| K
    Q -->|not yet| R
    K --> F["FlowExecutionService.resume"]
    F --> X["Stop: at most one<br/>dispatch per tick"]
```

With recovery disabled the tick does nothing and reports the outcome `disabled`. A record that is already `dispatch-reserved` or `running` with a live owner is left alone.

`FlowRecovery.tick` walks the records:

1. A record already `dispatch-reserved` or `running` whose owner process is dead becomes `uncertain` ("dispatch owner lost; automatic replay is refused"). A live owner is left alone.
2. For a Claude record, the tick only compares the clock with `next_check`. It never sends a prompt to find out whether the limit has passed.
3. For a Codex record, the tick runs the account read. It continues only when the read is fresh, comes from the same account and CLI version, reports that ordinary usage is allowed, and shows every window below exhaustion. Otherwise it schedules the next check.
4. A due record is **claimed**: under an exclusive lock, its state moves to `dispatch-reserved` with a random token and the current owner. Two ticks cannot both claim it.
5. The claimed flow runs through `FlowExecutionService.resume`, the same path as `garuda flow resume`. The record moves to `running` and its dispatch count rises.
6. The tick stops after one dispatch. Later ticks pick up other flows.

Each tick writes `tick-health.json`: an attempt (id, start time, owner) before any work, then its result. The outcome is the most significant one among `failed`, `attention`, `dispatched`, `dispatch-in-progress`, `quota-waiting`, `probe-unavailable`, `zero-pending` and `disabled`. `garuda recovery status` reads this file; it never probes quota or runs a tick.

## Step 5: the continuation is checked again

The resumed runner calls `admit` again, this time with the claimed record. Before any step launches it checks:

- the evidence digest still matches (no receipt or journal changed while waiting);
- the workspace checkpoint still matches ("workspace changed while waiting; retained work requires review");
- the configuration digest, source files and every role plan match admission;
- for Claude, the clock is past the reset plus margin; for Codex, a fresh account read still permits it.

Just before the pending step launches, `before_launch` checks the configuration and, for a Codex step, reads the account again. If quota ran out again in between, the flow takes the `flow.quota_wait` stop and the record goes back to waiting without running the step. A changed account, CLI version, configuration or workspace blocks the record instead.

The continuation starts the next attempt of the pending step. Earlier steps are not replayed, and a pending reviewer does not re-run the coder it was reviewing. The step's prompt includes a brief of the earlier attempt; the harness's own hidden state is not restored.

When the flow completes, the record becomes `completed`. If the continuation is interrupted, it becomes `uncertain` and is never replayed automatically.

To give up on a waiting continuation:

```bash
garuda recovery cancel <flow-session>
```

A harness upgrade during a long wait changes what a resumed step would launch, and for Codex the continuation then blocks because the CLI version no longer matches admission. With `harnesses.managed_versions: true` in the user-level `settings.yaml`, Garuda keeps the harness versions a flow started with installed until that flow ends; see [Recovery](../workflows/recovery.md).

## Checked flows wait in place

Quota recovery never runs a checked flow (`garuda flow run <flow> -t <task> --check <command>`), because only `garuda flow resume` restores the original check request. Instead, `garuda/flows/checked_quota.py` lets the process that ran the flow wait for the reset itself. If a Claude step stops with `flow.quota_wait`, its worker and every descendant were proven closed, and the reported reset is in the future, the process records itself as the waiter (`flow_quota_wait` in the flow's metadata), sleeps until the reset plus the same 120-second margin, and then continues as `garuda flow resume` would. A repeated limit waits again only for a strictly later reset, so a stale reset cannot loop. If the process is killed while waiting, the stop is still a settled, resumable `flow.quota_wait`.

## Outages are a different wait

A network drop, a provider overload or a harness that exits mid-turn is not a usage limit and never enters quota recovery. With `infra_wait: true` on the flow (or `flows.protections` on), such a step stops with the resumable `flow.infra_wait`, and the process that ran the flow waits and runs the step again (`garuda/flows/infra_wait.py`). See [How a flow runs, step by step](flow-engine.md#8-stops).

## Why it works this way

- **Never replay blindly.** A continuation runs only from a settled stop whose receipts, journal and workspace are exactly what was recorded. A lost dispatch owner makes the record `uncertain`, not "try again", because a step whose process might still be running must not run twice.
- **Evidence, not guesses.** Codex availability is proven with Codex's own read-only account interface. Claude has no such read, so Garuda uses only the reset Claude reported, plus a margin, or a fixed backoff. It never spends a prompt to probe the limit.
- **Small, owned footprint.** One marked crontab block, one wrapper and one store. Garuda edits only its own block and checks it can read the entry back before turning recovery on.
- **One engine.** Recovery is a service around `FlowExecutionService`, not a second runner. Leases, capacity, role checks and receipts work the same as in a manual `garuda flow resume`.

## Next steps

<div class="grid cards" markdown>

-   :material-language-python: **Next explainer: the SDK**

    ---

    What `SoftwareAgent`, `Conversation` and `Flows` do underneath, natively or on another harness.

    [:octicons-arrow-right-24: How the SDK maps onto the runtime](sdk.md)

-   :material-calendar-clock: **Turn recovery on**

    ---

    `garuda recovery enable`, which flows are covered, how to read the status, and the macOS LaunchAgent.

    [:octicons-arrow-right-24: Scheduled recovery](../features/scheduled-recovery.md)

-   :material-lifebuoy: **Handle a usage-limit stop yourself**

    ---

    What `flow.quota_wait` means, when a resume is refused, and how checked flows wait.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

</div>

Also: [How Garuda drives another harness over ACP](acp.md) (where `harness.limit_reached` comes from), [How a flow runs, step by step](flow-engine.md) (receipts, the journal and resume), [How one step runs for hours](long-steps.md) and [How checked flows prove the result](checked-flows.md) (why checked flows wait in place).
