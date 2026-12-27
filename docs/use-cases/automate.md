# Level 6 · Automate

<span class="gd-level">Level 6</span> Run Garuda without sitting at it: from
recipe files, shell scripts, CI jobs, an hourly recovery schedule, Python
programs and HTTP clients.

**After this level you can:**

- chain native agent steps in a recipe file with parameters;
- use `garuda run` in a script or CI job and act on its exit status and JSON;
- let Codex and Claude Code flows continue after a usage limit resets;
- call Garuda from Python or over HTTP.

## Before you start

- **Garuda installed** and one working run. See the
  [Quickstart](../overview/quickstart.md).
- **A provider API key** for recipes, the shell and CI examples, `garuda serve`
  and the SDK's default runtime: they run Garuda's native harness.
- **Logged-in Codex or Claude Code**, with roles set up
  ([Level 5](teams.md#set-up-your-roles)), for quota recovery. Recovery of
  Codex flows needs the host Codex ACP adapter version 2.1.1.
- **`jq` and `curl`** for the JSON and HTTP examples.

!!! note "To run a flow by itself, use triggers"
    [Triggers](../features/triggers.md) run a flow on a schedule, for a GitHub
    pull request or issue, or when another service calls a webhook.
    To run anything else on your own timetable, call the CLI from cron or CI as in
    [Use Garuda in scripts and CI](#use-garuda-in-scripts-and-ci).

## Recipes on this page

| Recipe | Use it when | Command |
|---|---|---|
| [Run a multi-step recipe](#run-a-multi-step-recipe) | You run the same fixed sequence of native-agent steps often, with parameters | `garuda recipe run fix-and-test.yaml` |
| [Use Garuda in scripts and CI](#use-garuda-in-scripts-and-ci) | Another program acts on one task's exit status and JSON output | `garuda run --json -t "…"` |
| [Background queue](#use-garuda-in-scripts-and-ci) (the "Background and poll" tab) | A script starts many tasks and polls them later | `garuda run --bg -t "…"`, `garuda sessions show SESSION --json` |
| [Continue quota-stopped Codex and Claude flows](#continue-quota-stopped-codex-and-claude-flows) | Eligible Codex and Claude Code flow steps should continue after their limit resets | `garuda recovery enable` |
| [Call Garuda from Python](#call-garuda-from-python) | You embed the agent in your own program | `SoftwareAgent` |
| [Call Garuda over HTTP](#call-garuda-over-http) | Another process submits and polls jobs | `garuda serve` |
| [Read a bounded file page or tail](#read-a-bounded-file-page-or-tail) | A program needs part of a large file without a model call | `ReadFileTool` |
| [Wait on a background job](#wait-on-a-background-job) | An agent started a server or a long build and must wait for it | `task_output` with `wait_seconds` |

## Run a multi-step recipe

<p class="gd-facts">Changes files: depends on the steps · Format: YAML</p>

**Use it when** you run the same plan → build → test sequence often.

Save this as `fix-and-test.yaml`:

```yaml title="fix-and-test.yaml"
name: fix-and-test
description: Analyze an issue, implement a fix, and run tests
parameters:
  - name: issue
    type: string
    required: true
  - name: test_command
    type: string
    default: "pytest"
steps:
  - agent: plan
    prompt: "Analyze this issue and propose a fix plan: {{issue}}"
  - agent: build
    prompt: "Implement the fix for: {{issue}}"
  - agent: build
    prompt: "Run {{test_command}} and fix any failures related to: {{issue}}"
```

Run it (recipe steps are native agents, so this needs a provider API key):

```bash
garuda recipe run fix-and-test.yaml --param issue="Login fails when the email has uppercase letters" --param test_command="pytest -q"
```

**What happens**

- Steps run in order. Each step's output is appended to the next step's prompt
  under "Prior step output".
- `{{name}}` placeholders are filled from `--param KEY=VALUE`, then from
  defaults.
- Each step needs `agent` (an agent name) and `prompt`, and can set `mode`
  (`interactive`, `eval`, `rigorous`, `readonly` or `standard`, the default).
- Recipe steps aren't saved as individual sessions. The recipe holds and
  heartbeats one workspace lease across the whole sequence, including MCP/tool
  setup and cleanup. Compatible readers can coexist; a conflicting writer is
  refused by the existing lease owner.
  Step-owned MCP and language services close before that lease is released,
  including when a step raises or is cancelled.

**Watch for**

- Garuda checks the whole recipe before it prepares a workspace or runs a
  step. It refuses unknown keys, an empty `steps` list, an unknown `mode`, a
  step agent that doesn't resolve, and a `{{name}}` that isn't a declared
  parameter, each with a typed `recipe.*` error and exit code 2.
- A missing required parameter (`recipe.param_missing`) or an undeclared
  `--param` (`recipe.param_unknown`) stops the recipe before any step runs.
- The recipe stops at the first failed step and tells you how many later
  steps did not run.
- Recipe steps are native agents. With only a Claude Code or Codex
  subscription, use a [flow](teams.md#run-a-plan-build-review-flow) instead.

[Garuda Starters](workflows.md) is the simpler entry for the five packaged
role/flow journeys. Recipes keep custom prompt sequences; they do not gain typed
flow artifacts, independent review or a new session/resume engine.

## Use Garuda in scripts and CI

<p class="gd-facts">Exit status: 0 when the run succeeds, non-zero otherwise</p>

**Use it when** another program decides what to do with the result.

The shell, JSON and Actions examples run Garuda's native harness and need a
provider API key. If your `garuda.yaml` sets `defaults: {role: …}` on an
external harness, `garuda run` uses that harness instead: `--mode eval` then
adds none of the native completion gates (the run reports what the harness
ended with, plus any `--check` or trusted project checks), and `--mode
readonly` needs the harness's Docker confinement image
(`workspace.readonly_unenforced` otherwise). Pass `--runtime native` to pin the
native harness.

=== "Shell script"

    ```bash
    if garuda run --mode eval --deadline-sec 1800 -t "Make the test suite pass"; then
      echo "Garuda accepted the result"
    else
      echo "Garuda could not finish" >&2
    fi
    ```

=== "JSON events"

    ```bash
    garuda run --json --mode readonly -t "List the public functions in src/api" > events.jsonl
    jq -r 'select(.type == "tool_call") | .payload.name' events.jsonl
    jq 'select(.type == "session_end") | .payload' events.jsonl
    ```

    `--json` prints one JSON object per line with `type`, `timestamp`,
    `session_id`, and `payload`. Types include `session_start`, `tool_call`,
    `tool_result`, `model_response`, `verification`, and `session_end`.

=== "GitHub Actions"

    ```yaml title=".github/workflows/garuda-review.yml"
    name: Garuda review
    on: pull_request
    jobs:
      review:
        runs-on: ubuntu-latest
        steps:
          # Check out the trusted base branch, so the pull request's own
          # .agent/ files and instructions never run. Its diff is only data.
          - uses: actions/checkout@v4
            with:
              ref: ${{ github.event.pull_request.base.sha }}
              fetch-depth: 0
          - uses: actions/setup-python@v5
            with:
              python-version: "3.12"
          - run: pip install git+https://github.com/Darshan2104/Garuda-openagent.git
          - run: |
              git fetch origin "pull/${{ github.event.pull_request.number }}/head"
              git diff HEAD...FETCH_HEAD > review.diff
          - run: garuda run --agent reviewer --mode readonly -t "Review the changes in review.diff and list concrete problems"
            env:
              OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
    ```

    The diff reaches the model, and read-only mode is a guardrail with
    [known gaps](../harness/permissions.md#read-only-gaps).
    GitHub masks the secret in logs, and pull requests from forks don't receive
    it. Run this only on changes you are willing to send to your provider.

=== "Background and poll"

    ```bash
    id=$(garuda run --bg --check "python -m pytest -q" -t "Fix the failing tests")
    while garuda sessions show "$id" --json | jq -e '.label | IN("queued", "working", "waiting")' >/dev/null; do
      sleep 10
    done
    garuda sessions show "$id" --json | jq '{label, verification, artifacts}'
    ```

    `--bg` prints only the session ID on stdout. A limit an ACP runtime cannot
    enforce (`--max-turns`, an invalid `--deadline-sec`, the spend caps) is
    refused at admission with the foreground error and exit status 2, also when
    no runtime is named and trusted routing (a rule or `default_runtime`)
    selects an ACP runtime. Only when an enabled runtime classifier would choose
    is the runtime unknown at admission; then the worker refuses, and the
    session reads `status: refused` with `background_refusal:
    run.acp_limit_unenforceable` and the message in `refusal_reason`.
    `sessions show SESSION --json`
    returns the same record the dashboard uses: `label`, the four-part
    `state`, `verification`, `self_check`, `queue`, `branch`, `approvals`,
    `flow`, `consults` and the bounded `artifacts` projection. `garuda sessions
    --json` lists every session.

    ??? note "Inspect what output a session kept (artifact references)"

        Inspect the retained output contract without printing its payload:

        ```bash
        garuda sessions show "$id" --json | jq '.artifacts.references[] | {owner, source, completeness, omitted_source_bytes, availability, retention}'
        ```

        `complete` means the identified source representation was captured in full.
        `partial` covers sampled or clipped observations, including a running
        background tail. Background completion requires the capture owner's EOF
        receipt and process-group settlement; launcher exit alone leaves a task
        incomplete and available for further polling. Unsafe or replaced logs are
        unavailable and remain registered for reconciliation, even while the command
        is running. `failed` preserves a capture failure. An otherwise known
        reference becomes `unavailable` when its payload is pruned, missing, changed
        or unsafe to open. For a delivered inline result, `omitted_view_bytes`
        describes bytes left out of its retained message. Stored-artifact descriptors
        describe their stored representation, rather than every later preview.
        A run's page in the dashboard shows the same states. The 14-day buffer policy is best effort, not a retrieval deadline.
        Older `.txt` buffers have `unknown` completeness and producer provenance;
        their current size and digest are labelled `observed` rather than invented
        as historical facts. Older version-1 typed child references already contain
        size/digest commitments: inspection and resume preserve those as `recorded`,
        refuse mismatching bytes, and leave unrecorded historical facts unknown.
        Inspection shares its source allowance across metadata,
        payloads and failed reads; exhausted verification remains unknown unless
        the retention owner has already confirmed pruning. That known unavailability
        survives skipped verification; missing bytes alone do not prove pruning. Omitted
        reference counts can be lower bounds when coverage is incomplete. Malformed
        flow metadata leaves declaration coverage unknown in CLI/API detail while valid
        retained buffers and failure causes remain visible. Invalid summary runtime
        identities are withheld locally rather than hiding independent artifacts.
        Malformed nested flow receipts are skipped locally; valid sibling attempts,
        buffers and causes remain visible in CLI/API detail and consult discovery.
        `.flow.coverage.receipts` becomes `unknown`, separately from declaration and
        journal coverage; it does not claim receipt integrity or verification. Unsafe
        metadata identities are withheld with per-field coverage, independently of
        payload redaction. Unsafe capture sidecar paths refuse buffer reads and
        inspection instead of falling back to legacy bytes, including when directory
        discovery clips before their exact sidecars. Exhausted sidecar checks leave
        availability unknown. A valid sidecar cannot replace a conflicting retained
        size/digest commitment. Unknown sidecar or repeated transcript fields preserve
        known producer, size and digest facts; resumed ordinary reads enforce those
        inherited commitments. Inspection refuses conflicting references, and resume
        refuses conflicting inherited records. Long provider IDs remain retrievable through their
        supported IDs and canonical discovered aliases. Cached reads preserve capture
        loss; archiving an already clipped inline result cannot restore its missing
        bytes. Malformed records or uninspected staging entries make coverage unknown
        rather than inventing artifact counts. Failure evidence reserves its final
        metadata recheck within the existing aggregate read limit, so exhausted
        optional artifact reads retain the original cause with unknown artifact
        coverage. Changed metadata still refuses the failure projection. Changed
        session/store directory bindings also refuse; regular directory replacement
        cannot redirect the projection into another project's payloads. Inline
        references become unavailable when their retained text is missing or no longer
        matches its recorded digest.
        With buffering disabled, pruning still retains known capture facts, while
        discarded inline bytes are unavailable with unknown integrity and view loss.
        Literal buffer-looking text does not change an inline capture's owner.
        Character-slice frames and receipt errors keep their exact bytes and budgets
        while retaining inline capture facts; embedded buffer-looking text stays text.
        Post-tool hooks cannot replace frame bytes, offsets or receipt-error contracts,
        even by recomputing hashes. Changed deliveries produce bounded failure feedback.
        Runner-generated lookup, argument and exception feedback also carries inline
        facts before hooks or storage. Its text cannot grant a collection worker a
        parent buffer; unretained earlier capture/loss facts stay unknown.
        Permission/hook refusals and native argument-parse feedback use the same
        bounded inline contract, so echoed names cannot widen collection access.
        Brief handoffs and collection workers use the same owner-aware discovery,
        so known inline or failed output cannot grant a parent buffer by mentioning it.
        Post-tool hooks may format a child summary within its delivery budget, but
        validated child output, delivery, schema and producer identity remain those
        captured before the hooks. Changing those facts makes delivery unavailable.
        A rejected or null capture contract grants no buffers; text-only compatibility
        applies to legacy messages with no capture contract.
        Unknown retrieval bindings preserve historical completeness and omissions;
        those facts do not establish current availability or grant access.
        Pruned buffer pointers explicitly leave current availability unverified;
        inspection and retrieval perform their existing owner checks.
        Pruning a typed child handoff retains its canonical result contract for resume.
        Native `garuda run --resume "$id" "Continue the investigation"` keeps the
        original producer identity while rebinding copied captures to the new storage
        session. Source selection uses the retained no-follow metadata reader before
        workspace or lease setup. Names, prefixes and latest remain project-scoped;
        explicit full ids and all-projects retain their existing meanings. A replacement
        before the later binding cannot bypass project authorization, and incomplete
        metadata budgets refuse selection. The source/store directory binding stays held through
        recovery, replay, discovery and copying. Cancellation waits for recovery to
        finish before releasing that source binding and workspace lease; replacements refuse before foreign
        payload reads. Child buffer-publication failures remain failed/unavailable
        facts with unknown payload size/digest, including event-only evidence, rather
        than disappearing or becoming retrieval references. Captures bind to the new
        session. Confirmed retention pruning survives older transcript availability
        during resume and exact-sidecar lookup after clipped discovery, including large
        captures and exhausted verification budgets. Unconfirmed loss remains unknown
        when unverified. Partial, failed and pruned facts survive, including event-only facts;
        copied corrupt payloads still fail their recorded integrity checks. Resume
        refuses malformed capture records and symlinked transcript/artifact inputs
        before a model prompt. If commitment discovery is incomplete, every copied
        payload needs a retained size/digest commitment; an unchecked legacy fallback
        refuses startup. Missing inheritance on a resumed source remains unknown
        across later resumes. Large regular saved transcripts remain replayable,
        while their bounded inspection can stay unknown. Bounded inherited facts can retain unknown coverage, and
        referenced child results keep their original producer and byte commitments.

Add `--trajectory run.jsonl` to also save the events to a file after the run.

**What happens**

- `garuda run` exits `0` when the run succeeds and non-zero otherwise, so a
  script can branch on it.
- `--json` prints one event per line on stdout; `--bg` prints only the session
  ID and returns at once.

**Watch for**

- A headless run has nobody to answer approvals, so risky actions are denied
  and recorded.
- With `defaults: {role: …}` on an external harness, `garuda run` uses that
  harness, not the native harness (see the start of this recipe). Pass
  `--runtime native` to pin the native harness.
- More exit codes, checks and budgets for scripts are in
  [CI and scripts](../features/ci-and-scripts.md).

!!! tip "JSON from the other commands"
    `garuda doctor --json`, `garuda agent show NAME --json`,
    `garuda agent check NAME --json`, `garuda memory list --json` and
    `garuda runtime list --json` are all meant for scripts. `doctor` and
    `agent check` exit `1` when they find an error.

## Continue quota-stopped Codex and Claude flows

<p class="gd-facts">Changes user crontab by default; optional macOS LaunchAgent · Schedule: minute 27 each hour · Output: JSON</p>

**Use it when** a sequential CLI flow uses Codex or Claude Code and should
continue after its subscription limit resets, even when the original Garuda
process has exited.

Quota-bound recovery requires the host Codex ACP adapter version 2.1.1.

Enable the user-owned schedule once, before starting the flows you want it to
cover:

```bash
garuda recovery enable
garuda flow run plan-build-review -t "Add bounded retry handling"
garuda recovery status
```

**What happens**

- `enable` installs one hourly check (minute 27) in your user crontab.
- A flow started after that, whose Codex or Claude Code step stops on a usage
  limit, is saved as a continuation. A later check resumes the pending step
  once the limit has reset. Completed steps are not rerun.
- `garuda recovery status` prints the schedule and every saved continuation as
  JSON.

**Watch for**

- Only eligible sequential CLI flows started **after** `enable` are enrolled.
  Old half-finished flows are not adopted.
- Not recovered: standalone `chat` or `run` sessions, flows run with `--check`,
  dashboard-started flows, parallel groups, and flows with step `retries`.
- Cron runs only while the host is awake and does not catch up a missed check.
- A check continues at most one flow; later flows wait for later checks.

The rest of this recipe is the detail behind those points. The feature page is
[Scheduled recovery](../features/scheduled-recovery.md).

`enable` installs one marked user-cron entry for `27 * * * *`. It preserves
unrelated entries and uses the current Python environment's absolute entry
point and the absolute Codex executable found at installation. Keep that Python
environment available; if you move or remove it, reinstall Garuda and run
`enable` again. Cron runs only while the host is awake and does not catch up a
check missed during sleep.

Only eligible sequential CLI flows started after recovery was enabled are
enrolled. Enabling it does not scan or adopt old half-finished flows. A Codex
step must be safely closed and have a quota-shaped failure; permission denials
and generic failures do not become quota retries. Codex's adapter reports a
reached plan limit as a generic `-32603 Internal error` with the cause in the
error's data; Garuda reads that cause and reports the step as
`harness.limit_reached` with Codex's own message, including its reset time
when Codex gives one, so the stop counts as quota-shaped. If the official quota read is
missing or temporarily unavailable, the eligible stop remains waiting with that
reason—it does not claim exhaustion or dispatch work.

Inspect the schedule and all saved continuations:

```bash
garuda recovery status
garuda flow show FLOW_ID
```

`recovery status` prints JSON. `flow show` and the dashboard's flow detail show
the recovery state, reason, and next check. In the schedule object, `enabled`
is persisted operator configuration, while `installed` validates the exact cron
schedule and command for this private root and its owner-only executable regular
wrapper. If installation is missing or mismatched, `reason` explains why;
`reason` is null when installation is verified. Status does not run the wrapper
or check whether its interpreter and packages remain usable.

`tick_health` answers whether ticks actually ran, separately from installation.
Every tick records its attempt first and then its own result, including ticks
with nothing to do:

```json title="What you should see (part of garuda recovery status)"
"tick_health": {
  "state": "zero-pending",
  "last_attempt": {"tick_id": "…", "started_at": 1800003600.0, "owner": {"pid": 4242}},
  "last_result": {"tick_id": "…", "outcome": "zero-pending", "pending": 0, "dispatches": 0,
                  "reason": "no continuation is waiting for quota"},
  "last_dispatch": null, "attempts": 12, "dispatches": 1
}
```

??? note "Every `tick_health` state"

    `state` is `never-ran` before the first tick, `running` while a live tick has
    not finished, and `uncertain` when the latest attempt ended without recording a
    result. Otherwise it is the latest outcome: `disabled`, `zero-pending`,
    `probe-unavailable` (no quota observation), `quota-waiting`,
    `dispatch-in-progress` (another tick holds the claim), `dispatched`, `attention`
    (a flow is blocked or uncertain; every later tick stays at `attention` and
    names the flow until you resolve or cancel it) or `failed`. `last_dispatch`
    changes only when a tick's own claim actually resumed a continuation. If the
    cron entry is installed but `last_attempt` is old, the scheduler is not running
    the wrapper. An unreadable `tick-health.json` never stops a tick or hides the
    schedule and flows: ticks still run and report `health_error`, and status shows
    `tick_health` as `unknown` with a reason until you inspect and remove the file.

Enablement is published only after successful installation readback. If
`enable` fails with an OS error such as `Operation not permitted`, recovery
stays disabled. Resolve the reported user-crontab error before retrying
`garuda recovery enable`, then inspect `garuda recovery status`. An existing
private watcher for old flows does not enroll future flows in built-in recovery.

You can also run a check immediately:

```bash
garuda recovery tick
```

??? note "What a check verifies before it continues a Codex flow"

    Each tick uses the official Codex read-only account/rate-limit interface. The
    automatic path is limited to the verified Codex CLI versions `0.159.3` and
    `0.163.0`; it requires the enrolled account and version to match, ordinary use
    to be affirmatively allowed, and every reported window—including a weekly
    window—to be below exhaustion. Evidence that cannot affirm availability never
    launches work. A missing or temporarily unavailable quota observation leaves
    the continuation `waiting-for-quota` with its reason and next check; later ticks
    try again. A changed account/version identity, configuration or source identity,
    workspace, or receipt blocks the continuation instead. A tick dispatches at
    most one eligible flow; later flows wait for later ticks.

    Quota is checked again after the dispatch claim and before the resumed step. If
    another process consumes the available quota in that gap, the flow returns to
    `waiting-for-quota`; it is not treated as a permanent failure or replayed.

    Continuation keeps existing workspace edits and completed step receipts. A
    quota-stopped reviewer continues as the pending reviewer without rerunning its
    completed coder, and the existing review-round budget is preserved. Garuda
    uses saved flow and workspace context; it does not promise restoration of the
    terminal's exact model state and never replays a transcript or completed shell
    actions. If dispatch ownership is lost, the continuation becomes `uncertain`
    and is not replayed automatically.

Cancel one continuation that has not dispatched, or disable future automatic
checks:

```bash
garuda recovery cancel FLOW_ID
# The shared session cancellation path reaches the same pending continuation:
garuda sessions cancel FLOW_ID
garuda recovery disable
```

`cancel` revokes that pending continuation and refuses one already dispatched;
the shared session Stop/cancel action uses the same rule. Neither is a stop for
an already dispatched flow. `disable` first disables automatic dispatch and
then removes only Garuda's marked cron block. It does not cancel or signal a
live flow.

### Claude flows

A Claude Code step that hits its usage limit stops the flow with
`flow.quota_wait`, not `flow.step_failed`, whether or not recovery is enabled.
The stop records the limit's window and reset, and `garuda flow show` prints
them:

```text title="What you should see"
flow plan-build-review: stopped
  stopped at step build: flow.quota_wait: step build did not complete: harness.limit_reached: You've hit your limit ...; the five_hour limit resets at 2026-11-26 15:00 UTC (agent error -32603)
  cause: AcpUsageLimitError: harness.limit_reached: ...
  limit: five_hour; resets at 2026-11-26 15:00 UTC
```

Claude has no documented read-only quota interface, so the tick never checks
Claude's quota and never sends a prompt to test it. It uses the reset time that
Claude reported when it stopped the step. An enrolled flow waits in
`waiting-for-quota` until two minutes after that reset. The first tick after
that resumes the pending step as a new attempt. Completed steps are not rerun.
If the limit is hit again, for example a weekly window, the flow waits for the
new reset. If Claude reported no reset, or a reset that has already passed, the
flow still waits, and the tick tries the step again after 1 hour, then 2, then
4, then every 8 hours. `garuda recovery status` and `flow show` show
`quota_source: claude`, the window (`rate_limit_type`), `reset_at` and
`next_check`. `garuda flow resume` refuses with `flow.quota_wait` before a
reported reset. Without recovery, `garuda flow resume` reruns the stopped step
whenever you choose.

Claude recovery cannot check which account is logged in. The same admission,
configuration, source, workspace and receipt checks as for Codex still apply,
and so do the refusals below. `garuda recovery enable` needs a Codex
executable on `PATH` unless your `~/.agent/garuda.yaml` defines roles and none
of them (fallbacks included) uses Codex. A Codex flow enrolled without a
recorded Codex executable is blocked, not resumed. The schedule keeps the
`PATH` it was installed with, which is how the resumed step finds
`claude-agent-acp`. A checked flow (`--check`) is never enrolled; it waits
out a Claude limit in its own `garuda flow run` process instead and then
continues under its original checks (see
[Usage limits in checked flows](../workflows/recovery.md#usage-limits-in-checked-flows)).
A step's `retries` never rerun a quota wait.

This release does not recover standalone `chat` or `run` sessions,
check-protected or dashboard-owned flows, parallel groups, or flows with step
`retries`. When recovery is enabled, an owned/check-protected/dashboard flow,
a parallel flow or a retrying flow shows an `unsupported` recovery state and
reason in flow status instead of appearing enrolled.

### macOS LaunchAgent backend

On macOS, opt into a per-user LaunchAgent instead of cron. If another recovery
backend is installed, disable it first:

```bash
garuda recovery disable
garuda recovery enable --backend launchd
garuda recovery status
garuda recovery disable
```

The first disable targets the previously saved backend; subsequent status and
disable commands use the saved `launchd` backend automatically. Enable without
`--backend` continues to select cron. Switching requires the previous backend's
verified removal; a failed disable must be resolved before enabling another.
Off macOS, `--backend launchd` is refused without saving that backend. A
`launchd` backend already saved for the root cannot have a loaded job there, so
`garuda recovery disable` returns it to the cron default.

??? note "How the LaunchAgent is installed, checked and removed"

    The LaunchAgent has a label derived from the absolute recovery root and a `0600`
    plist under `~/Library/LaunchAgents`. It schedules minute 27 of each hour and
    invokes the same private wrapper with the installed interpreter, Codex path and
    guarded tick. Keep those executables available. Enable publishes `enabled: true`
    only after exact plist, private wrapper and loaded-job readback. A launchctl or
    platform failure leaves recovery disabled. Disable unloads only the matching
    label and removes only its exact plist, preserving unrelated jobs. A failed
    enable can leave disabled artifacts for inspection; retry disable after resolving
    the reported failure.

    `status` reports installation separately from `tick_health` and never runs the
    wrapper or probes quota. If launchctl cannot establish state, `installed` is
    false and `job_count` is null, rather than claiming zero jobs. A loaded job can
    be idle between checks; installation does not prove successful ticks. Launchctl
    uses the current user's GUI login domain; unavailable domains fail installation.
    Sleep, wake, logout/login and reboot catch-up behavior have not been validated
    in a live platform smoke test for this backend. No wake or catch-up guarantee is
    claimed; inspect recorded tick times after those transitions.

## Call Garuda from Python

<p class="gd-facts">Async API · Runs the same native harness as the CLI (needs a provider API key), or one external harness with <code>runtime=</code></p>

**Use it when** Garuda is one part of a larger Python program.

=== "One task"

    ```python
    import asyncio

    from garuda.sdk import SoftwareAgent


    async def main():
        agent = SoftwareAgent(workspace=".", agent="build", mode="readonly")
        result = await agent.run("Summarize this repository")
        print("success:", result.success, "turns:", result.turns)
        print(result.final_message)


    asyncio.run(main())
    ```

=== "Conversation"

    ```python
    import asyncio

    from garuda.sdk import SoftwareAgent


    async def main():
        conversation = SoftwareAgent(workspace=".").conversation()
        try:
            first = await conversation.run("Find the slowest test in tests/")
            print(first.final_message)
            second = await conversation.run("Now make it faster without changing what it checks")
            print(second.final_message)
        finally:
            await conversation.close()


    asyncio.run(main())
    ```

A conversation keeps one session across turns. Close it when you are done.

??? note "Conversations and external harnesses: what is refused, and the errors raised"

    A conversation inherits the agent instance's registered tools and explicit
    `load_project_tools` choice. Tool registrations are snapshotted when you call
    `conversation()`; later registrations affect later conversations. Different
    agent instances keep separate tool registries.
    Closing a conversation backed by an ACP harness saves the last turn's outcome
    and final message. The ACP result has no independent verification by default:
    `success` is `True` when the harness ended its turn, whatever it answered.
    The session saves the harness as `model: acp:<runtime>` and `agent: <runtime>`,
    as `garuda run` does, and each turn's usage report goes to the usage ledger.
    Cancelling the task awaiting an ACP `run()` cancels the turn as
    `close()` would: Garuda sends the harness `session/cancel` (waiting at most two
    seconds), reaps it, records the turn cancelled and re-raises `CancelledError`.
    The conversation's runtime is then closed: a later `run()` raises
    `RuntimeClosedError`, so start a new conversation for the next task.
    An unknown agent name or a missing agent file raises
    `garuda.sdk.AgentNotFound` (a `FileNotFoundError`, code `agent.not_found`) from
    `AgentSpec.load`, `AgentSpec.from_file` and `run()`. A local `workspace=` that
    does not exist raises `garuda.sdk.WorkspaceMissing` (a `FileNotFoundError`, code
    `workspace.missing`), and one that is not a directory raises
    `garuda.sdk.WorkspaceNotDirectory` (a `NotADirectoryError`, code
    `workspace.not_directory`); both are `garuda.sdk.WorkspaceUnavailable` and are
    raised by `run()` before any session starts. The codes match the CLI's.
    A harness uses its own tools, so a run on an ACP runtime with registered tools
    or `load_project_tools=True` raises `garuda.sdk.ToolsUnsupportedOnRuntime` (a
    `ValueError`, code `sdk.tools_unsupported`) before the harness starts.
    The harness also runs its own configured model and agent, so `model=`,
    `reasoning_model=`, `collection_model=`, `model_binding=` or an `agent=` other
    than the default `"build"` (a name, mapping or `AgentSpec`) raises
    `garuda.sdk.OptionsUnsupportedOnRuntime` (a `ValueError`, code
    `sdk.options_unsupported`) before the harness starts, instead of being ignored.
    The same error refuses `mcp_config=` (Garuda does not forward MCP servers to a
    harness) and any `mode=` other than the default `standard` or `interactive`.
    The SDK runs the harness in the mode its default permission allows, so a
    `readonly` request is refused rather than run wider; `eval` and `rigorous`
    gates exist only in the native harness. For a confined readonly harness run, use
    `garuda run --runtime <id> --mode readonly`.
    The SDK starts the harness on this host against the local workspace, so a
    `workspace_kind=` other than `"local"`, a `docker_image=` or a `docker_host=`
    raises the same `OptionsUnsupportedOnRuntime` rather than being ignored; the
    CLI's `--mode readonly` run is the way to confine a harness in Docker.
    Each `SoftwareAgent.run` on an ACP runtime starts a fresh harness session, so
    `resume=`, `resume_all_projects=True` and `events=` raise the same
    `OptionsUnsupportedOnRuntime` instead of being dropped. For several turns in one
    harness session, use `agent.conversation()`; to continue a saved session on a
    harness, use `garuda run --runtime <id> --resume SESSION -t "..."`.
    An unknown `runtime=` raises `garuda.sdk.UnknownRuntime` (a `ValueError`, code
    `harness.unknown`, the CLI's code) from `SoftwareAgent.run`, `Conversation.run`
    and `Conversation.switch_runtime`; its `known` attribute lists the configured
    runtime ids.
    If the harness fails to start, Garuda closes it and records that session as
    failed; the next `run` starts a new harness session.

=== "Your own tool"

    ```python
    import asyncio

    from garuda.sdk import SoftwareAgent
    from word_count import WordCountTool  # the class from Level 3


    async def main():
        agent = SoftwareAgent(workspace=".")
        agent.register_tool(WordCountTool())
        result = await agent.run("How many words are in README.md?")
        print(result.final_message)


    asyncio.run(main())
    ```

=== "An agent definition"

    ```python
    import asyncio

    from garuda import AgentSpec, SoftwareAgent


    async def main():
        spec = AgentSpec.load("api-summary", workspace=".")
        agent = SoftwareAgent(workspace=".", agent=spec.narrow(limits={"max_turns": 12}))
        result = await agent.run("List the public functions in src/calc")
        print(result.output)  # the validated JSON, when the agent has an output schema


    asyncio.run(main())
    ```

    `AgentSpec.load` resolves a name exactly as `garuda run --agent NAME` does.
    `narrow(...)` returns a stricter copy (fewer turns, fewer tools, a tighter
    permission mode). It validates values against the agent definition schema
    and refuses looser settings with `agent.narrow_refused`.
    See [structured JSON output](customize.md#get-structured-json-back).

**What happens**

- `SoftwareAgent.run` returns a result with `success`, `turns`,
  `final_message` and, when the agent has an output schema, `output`.
- The default runtime is the native harness, as in the CLI. `runtime=` runs one
  turn on an external harness instead.
- To run a whole flow (your `garuda.yaml` roles and steps) from Python, use
  `Flows`:

    ```python
    import asyncio

    from garuda.sdk import Flows


    async def main():
        flows = Flows(".")  # the project here, as `garuda flow run --workspace .` finds it
        result = await flows.run("plan-build-review", "Add bounded retry handling",
                                 on_event=lambda event: print(event.kind, event.step or ""))
        print(result.flow_id, result.state, result.stop.code if result.stop else "")


    asyncio.run(main())
    ```

    See [Run workflows from Python](../sdk/workflows.md).

**Watch for**

- On an external harness, `SoftwareAgent.run` denies every permission request
  the harness sends. Use a conversation with an approval handler to answer
  them yourself.
- A harness uses its own model, agent and tools, so the native-only options
  (`model=`, a non-default `agent=`, registered tools, `mcp_config=`, Docker
  options, `resume=`) raise an error before the harness starts instead of
  being ignored. The collapsed note above lists each one.

Custom environments implement `read_bytes(path)` alongside `read_file(path)` and
`write_file(path, content)`; image, PDF and spreadsheet tools use it under the
same backend file-path policy.
For workspace-policy refusals, raise `WorkspaceAccessDenied` from
`garuda.workspace.protocol` so the run records denial evidence. Ordinary OS
`PermissionError` stays a tool error. Environments that omit `workspace_root`
retain the permission engine's configured root.

`SoftwareAgent` also accepts `model=`, `workspace_kind=` (for example
`"docker"`) and `docker_image=` for the native harness, and `runtime=` to run one
turn on an
[external harness](advanced.md#run-a-task-with-claude-code-codex-or-another-harness),
which refuses the native-only model, agent and Docker options with
`OptionsUnsupportedOnRuntime`.
On a harness, `SoftwareAgent.run` denies every permission request the harness
sends (shell commands, edits), the same as a headless `garuda run --runtime claude`;
use `agent.conversation()` with `Conversation(approval_handler=...)` to answer
them yourself.
On the native runtime, `agent.run(task, resume="latest")` continues this
workspace's newest saved session; pass `resume_all_projects=True` for the newest
one anywhere. An ACP runtime refuses `resume=` (see above); use a `Conversation`
for multi-turn work there.

??? note "Approval handlers in the SDK"

    Native session `approval_handler` callbacks receive the action string and are
    serialized by the session broker. A callable object can opt into request-aware
    dispatch by defining async `ask_request(request)`; when callable, that method
    receives the approval request (including child requester identity and a
    presentation-time `queue_length` count) instead of calling the object with the
    action string. Callbacks must cooperate with async cancellation: awaiting
    `asyncio.to_thread` cannot stop the underlying thread on withdrawal, so blocking
    work may outlive its prompt and overlap the next callback. `TerminalApprover`
    handles stale stdin reads, but requires all approval users of one stdin to share
    one event loop. The CLI follows this single-loop contract.

### Stream live model deltas

<p class="gd-facts">Native runtime · Opt-in · The result stays authoritative</p>

Pass `on_delta` to `SoftwareAgent.run` or `Conversation.run` to receive the
same `LiveDelta` fragments the native harness forwards while a model call streams.
The callable may be synchronous or async; `delta.kind` is `text`, `reasoning`,
or `discard`.

```python
import asyncio

from garuda.sdk import SoftwareAgent


async def main():
    def show(delta):
        if delta.kind == "text":
            print(delta.text, end="", flush=True)
        elif delta.kind == "discard":
            print("\n[stream discarded; rendering the assembled answer]")

    result = await SoftwareAgent(workspace=".").run(
        "Summarize this repository", on_delta=show,
    )
    print("\n" + result.final_message)


asyncio.run(main())
```

Deltas are advisory. Tool calls, usage, completion and the returned
`AgentResult` still come from the fully assembled model response, so a consumer
cannot change what the run does. A consumer that raises is detached for that
model call; the run continues and the `model_response` event records
`live_consumer_error`. When a broken stream falls back to a non-streaming call,
the consumer receives one `discard` delta so a renderer drops what it already
showed instead of duplicating it. Only the native runtime forwards deltas:
passing `on_delta` with an ACP runtime raises `ValueError` before anything
launches.

## Call Garuda over HTTP

<p class="gd-facts">JSON-RPC 2.0 over HTTP POST · Loopback by default · Bearer token required</p>

**Use it when** an editor plugin, service, or another language needs to submit
tasks.

`garuda serve` jobs run Garuda's native harness, so they need a provider API key.
Start the server with a token you choose:

```bash
export GARUDA_SERVE_TOKEN=replace-with-a-long-random-string
garuda serve --workspace . --port 8765
```

If you don't set a token on loopback, Garuda generates one and prints it once.
Binding a non-loopback `--host` without a token is refused.

??? note "Request limits: body size, timeouts and concurrent requests"

    Authorization and Origin are checked from the headers before reading the body;
    browser requests and missing or invalid bearer tokens receive HTTP 401. These
    early JSON-RPC errors have `id: null` because the body has not been read.
    Bodies are limited to 32 MiB, with a 30-second read timeout. At most 32
    authenticated requests can read bodies or dispatch ordinary methods at once;
    excess requests receive HTTP 503 and close. Long synchronous `run` dispatches
    have a separate 32-slot limit so status and cancel remain available. Header
    reads have a separate 128-connection cap and five-second deadline. At that cap,
    a new connection replaces the oldest pending header read, so idle unauthenticated
    clients cannot occupy authenticated request slots.

Submit a job, then poll it:

```bash
curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":1,"method":"submit","params":{"task":"Summarize this repository","mode":"readonly"}}'

curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":2,"method":"status","params":{"job_id":"JOB_ID"}}'

curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":3,"method":"result","params":{"job_id":"JOB_ID"}}'
```

Replace `JOB_ID` with the `job_id` returned by `submit`.

| Method | Does |
|---|---|
| `health` | Returns `{"status": "ok", "version": …}` |
| `submit` | Starts a job. Params: `task`, plus optional `agent`, `mode`, `workspace`, `workspace_kind`, `model`, `resume` |
| `status` | Job `state`, `success`, `error`, turn count, and event count |
| `events` | New events since `cursor`, for streaming progress. `cursor` is an integer >= 0 (absent or `null` means 0); anything else is refused as invalid params (`-32602`). Pass the returned `cursor` to the next poll |
| `result` | `state`, `success`, `error`, `final_message`, and `turns` once the job is done |
| `cancel` | Stops a job |
| `run` | Runs a task and waits; returns the result and all events |
| `jobs`, `sessions`, `list_agents` | Lists jobs, saved sessions, and profiles |
| `runtime_list`, `runtime_inspect`, `runtime_handoff`, `runtime_recover`, `runtime_support` | Runtime operations; see [Level 7](advanced.md) |

A job's `state` is `queued`, `running`, `succeeded`, `failed`, or `cancelled`.
`succeeded` means the run finished and reported success. `failed` covers a run
that raised and a run that finished unsuccessfully (turn budget or deadline
exhausted, model error, spend limit, invalid output). In the second case
`result` still returns `final_message` and `turns`, and `error` carries the stop
reason, such as `max_turns`. Earlier versions reported such unsuccessful runs
as `succeeded`.

`status` reports `success` as `null` while the job is `queued` or `running`,
`true` for `succeeded`, `false` for `failed`, and `null` for `cancelled`: a
cancelled run was stopped before it produced a verdict, so read `state` to tell
it from an unfinished job. The dashboard's `GET /api/jobs/<id>` uses the same
rule. `result` keeps `success` a boolean and reports `false` for a cancelled job.

`submit` and `run` refuse bad input before any job or session exists, with the
codes `garuda run` uses: `task.missing` (task absent, not a string, or blank),
`workspace.missing` / `workspace.not_directory`, `agent.not_found`,
`session.not_found` (`resume`), `model.invalid`, and `mode.invalid` (a mode
other than the `--mode` choices). A request that sends a definition or file
(`agent_file`, `agent_spec`, `definition`, or a non-name `agent`) is refused
with `agent.inline_over_http`; the limits below add `agent.not_allowed` and
`serve.launch_override_refused`. The error is JSON-RPC `-32602` with the code
in `error.data.code` and as the message prefix. An unknown method is `-32601`.
A request without an `id` is a notification: it runs, and the reply is an
empty HTTP 204.

**Watch for**

- Requests that carry a browser `Origin` header are rejected, so a web page you
  visit can't drive the server.
- `--max-jobs` limits concurrent jobs (default 4).
- Binding a non-loopback `--host` without a token is refused.
- Without `--allow-agent` or `--permission-ceiling`, an authenticated caller
  can choose the workspace and other launch settings. Limit them as below.

**Limit what a request can ask for.** A request names an agent; it can never
send a definition. Pin down which names are allowed and how loose their
permissions may be:

```bash
garuda serve --workspace . --agent build --allow-agent build --allow-agent reviewer --permission-ceiling smart
```

- `--allow-agent NAME` (repeatable) lists the agents a request may select;
  anything else is refused with `agent.not_allowed`.
- `--permission-ceiling` is the loosest mode a requested agent may run with
  (default: that of `--agent`), so naming `garuda/harbor` can't raise the
  server's authority.
- With either limit configured, launch settings stay with the operator: requests
  cannot change `workspace`, `workspace_kind`, `docker_host`, `docker_image`,
  `agents_dir`, or `mcp_config`. Repeating the configured value is accepted;
  a differing value is refused with `serve.launch_override_refused`.
  Choose these settings when starting the server. Without either explicit limit,
  authenticated callers retain control of these launch settings.

## Read a bounded file page or tail

**Use it when** a program needs one page or the end of a large file,
deterministically and without a model call:

```python
import asyncio
from garuda.tools.files import ReadFileTool
from garuda.tools.protocol import ToolContext
from garuda.workspace.local import LocalEnvironment

async def inspect():
    tool = ReadFileTool()
    env = LocalEnvironment(".")
    ctx = ToolContext(session_id="inspection")
    page = await tool.execute(
        {"path": "README.md", "offset": 20, "limit": 10, "bounded": True}, env, ctx)
    tail = await tool.execute(
        {"path": "README.md", "tail": True, "limit": 5}, env, ctx)
    print(page.content, tail.content)

asyncio.run(inspect())
```

Local and sandbox reads decode UTF-8 in 1 MiB blocks and retain at most 2000
lines and 2000 displayed characters per line. Offsets stream through the
preceding bytes without a total-size ceiling, so a late page costs I/O like the
whole-file read it replaces but bounded memory. Tail seeks backwards from EOF in
8 KiB blocks and decodes only the located tail, so its cost follows the tail's
size, not the file's; when that tail starts beyond the first 1 MiB, line numbers
and `total_lines` are unknown and earlier bytes are not UTF-8 validated. Counts
are exact only after a scan from the start reaches EOF; otherwise `total_lines`
is unknown. Concurrent changes are not a file snapshot. Newline handling
retains existing `str.splitlines()` semantics.

**Watch for**

Docker and remote backends explicitly do not support bounded text reads yet.
`bounded=True` or `tail=True` refuses there; ordinary reads keep their existing
whole-file compatibility path. Custom environments can implement the optional
`BoundedTextEnvironment` protocol from `garuda.workspace.text_reads`. This
capability must use the backend's existing path policy; it grants no new file
access. Existing `read_file()` callers keep their original contract.

Native SDK and dashboard conversations checkpoint the full shared message
history and working state during each turn. Closing persists the actual last
turn outcome, including failure or cancellation. The held conversation owns
one session event span, so a multi-turn chat can pass recovery audit and resume
through `SoftwareAgent.run(..., resume=SESSION_ID)`.

## Wait on a background job

**Use it when** an agent that starts a server or a long build with `bash_background` can wait
for it in one call instead of a sleep-and-poll loop, where every poll is a full
model turn:

```python
import asyncio
from garuda.tools.background import BashBackgroundTool, TaskOutputTool
from garuda.tools.protocol import ToolContext
from garuda.workspace.local import LocalEnvironment

async def wait_for_server():
    env, ctx = LocalEnvironment("."), ToolContext(session_id="wait-demo")
    started = await BashBackgroundTool().execute(
        {"command": "python -m http.server 8765"}, env, ctx)
    task_id = started.content.split("task ")[1].split(" ")[0]
    ready = await TaskOutputTool().execute(
        {"task_id": task_id, "wait_seconds": 30, "until": "Serving HTTP"}, env, ctx)
    print(ready.content, ready.metadata["wait"])

asyncio.run(wait_for_server())
```

`task_output` with `wait_seconds` returns as soon as the task exits, as soon as
output written since the last read matches the optional `until` regex, or when
the wait runs out. The first line after the status says which, also in
`metadata["wait"]["reason"]`:

- `exited`: the task finished.
- `matched`: new output matched `until`; the matching text is in the summary and
  in `metadata["wait"]["match"]`, even when more output followed it.
- `ended_unsettled`: the task's processes are gone but its output capture never
  confirmed completion (for example the capture monitor was killed). No more
  output can arrive, so the wait stops; the output may be incomplete.
- `until_failed`: the `until` search could not run, for example a backtracking
  pattern used more than 2 s of CPU in one probe.
- `timeout`: the wait ran out; the summary states the task's real state.

`until` is searched over every byte written since the call started, exactly
once, in bounded chunks (with an overlap, so a match across a chunk edge is
found), however much output arrives between probes. The regex runs in the probe
process under a CPU timer, never on the agent's event loop. `until` given without
`wait_seconds` waits up to 60 seconds rather than being ignored.

The body is only the output new since the previous read, cut to `tail_bytes`.
One wait lasts at most 300 seconds and at most `command_budget_fraction`
(default half) of the run's remaining wall-clock time, so it never outlasts the
run; cancelling the run interrupts it. Without `wait_seconds` or `until` the tool
returns the ordinary output tail at once, as before.

A foreground `bash` call that is only `sleep N`, or `sleep N` followed by one
simple check such as `cat log`, with N of 10 seconds or more, gets a short
`[hint]` pointing at this pattern when `bash_background` is usable (offered to
the agent and not on the bubblewrap backend, where it always refuses). If the
command's timeout cut the sleep short, the hint says so. It is advice; the
command still runs.

## Next steps

<div class="grid cards" markdown>

-   :material-stairs-up: **Level 7 · Advanced**

    ---

    External harnesses, handoffs and routing.

    [:octicons-arrow-right-24: Open Level 7](advanced.md)

-   :material-source-branch-check: **CI and scripts**

    ---

    Exit codes, JSON output, checks and budgets for unattended runs.

    [:octicons-arrow-right-24: Read](../features/ci-and-scripts.md)

-   :material-clock-check-outline: **Scheduled recovery**

    ---

    Continue Codex and Claude Code flows after a usage limit resets.

    [:octicons-arrow-right-24: Read](../features/scheduled-recovery.md)

-   :material-language-python: **Python SDK**

    ---

    Runs, conversations, custom tools and flows from Python.

    [:octicons-arrow-right-24: Read](../sdk/index.md)

</div>
