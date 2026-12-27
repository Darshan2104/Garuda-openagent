# Checked flows

A checked flow ends with a test command you chose, and only that command can make the flow's result verified.

<p class="gd-facts" markdown>Before you start: <span class="gd-pill">Linux only</span> ·
a flow that runs ([Your first flow](first-flow.md)) · a command that exits 0
when the work is good, such as your test suite</p>

A **checked flow** ends with acceptance checks that you chose, such as your
test suite. Garuda runs them once, after every step and review has settled,
against the final workspace, and records a receipt for each. Only those
checks can make a flow's result **verified**; a passing review cannot.

Use a checked flow when the result must meet a bar you stand behind, when a
flow runs unattended, or when you want a crashed or interrupted step to be
resumable (checked flows run each step in a supervised worker).

## Quick example

Use `--check` to check one run. The command runs after the last step.

```bash
garuda flow run plan-build-review -t "Add a --version flag" --check "python -m pytest -q"
```

```text title="What you should see"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: passed (user-request)
{"flow_session": "5d4e57e4-…", "state": "completed"}
```

```mermaid
flowchart LR
  steps["steps and reviews<br/>each in a supervised worker"] -- "all settled" --> checks["your checks run once<br/>on the final workspace"]
  checks -- "every check exits 0" --> passed(["verification: passed"])
  checks -- "a check fails" --> failed(["verification: failed"])
  none["a flow with no check"] --> unavailable(["verification: unavailable"])
  click steps "../recovery/#crash-continuation-checked-flows" "Crash continuation"
  click checks "#check-entries" "Check entries"
```

!!! warning "Checked flows run on Linux only"
    On macOS and other hosts a checked `garuda flow run` refuses with
    `flow.verification_unavailable` before any step starts. Run the flow
    without checks and run your tests yourself.

## Make a flow checked

A flow is checked when either holds:

- you pass `--check COMMAND` (repeatable) to `garuda flow run`; or
- your `garuda.yaml`, or a project `garuda.yaml` you trusted, lists
  `checks:`. Configured checks apply to **every** `garuda flow run` and
  `garuda run` from then on.

Checks from all sources join; an identical check runs once. A flow without any
check has verification `unavailable`. The dashboard's `build-review` starter
selects your authorized configured checks itself; planning starters do not.

## Check entries

`checks` is a list. Each entry is a shell string or a mapping:

```yaml title="garuda.yaml"
checks:
  - "python -m pytest -q"
  - {run: [npm, test], cwd: web, env: {CI: "1"}}
  - {run: "python -m pytest -q -p no:cacheprovider", mode: docker, image: my-checks:latest}
```

| Key | Meaning |
|---|---|
| `run` | A shell string, or an argument list run without a shell |
| `cwd` | A relative path inside the repository (default `.`) |
| `env` | Variable names to strings; quote numbers (`"8080"`) |
| `mode` | `host` (default) or `docker` |
| `image` | For `mode: docker` only; default `python:3.12-slim`, never pulled |

A `docker` check runs in a container with the workspace mounted read-only at
`/workspace`, no network, as your user (never root), with only the check's
`env`. Without Docker or the image, `flow run` and `flow resume` refuse before
any step starts, so no quota is spent. Checks recognise composed launchers
such as `uv run python -m pytest` and `poetry run python -m pytest`.

## Project checks and trust

To require checks for every run in a repository, put them in a project
`garuda.yaml` at its root (or let `garuda init --project` propose them from
marker files such as `pyproject.toml` and `package.json`), then trust it:

```bash
garuda init --project
garuda config trust
```

Until you trust the file, runs ignore its checks and say so
(`config.project_untrusted`). Trust covers the exact bytes; any edit needs
trust again, and trusting needs a terminal.

## Check time limits

A check command may run for 900 seconds and a flow's whole check phase for
3,600 seconds by default:

```yaml title="garuda.yaml"
check_limits: {timeout_sec: 7200, phase_timeout_sec: 21600}
```

`timeout_sec` (up to 4 hours) bounds one command; `phase_timeout_sec` (up to
12 hours) bounds all checks of a checked flow together. Your file may raise
them; a project file may only lower them. A command that runs out fails as
timed out; a phase that runs out stops verification with
`verification.phase_timeout`. The limits are frozen into the flow's check
request, so `flow resume` keeps them.

## What "checked" guarantees

- **Who owns verification.** A check counts only when it comes from you:
  `--check` (`user-request`), your user file (`user-config`) or a project file
  you trusted (`trusted-project`). The verdict names that authority, for
  example `verification: passed (user-request)`.
- **What it ran against.** Each receipt records the exact command, the
  candidate (the code it ran against), the exit code, timing and result. The
  flow keeps its workspace lease until the receipts and verdict are recorded,
  so nothing else edits the workspace in between.
- **When it runs.** Once, after every step and review has settled. A check
  that changes the code it checks, or depends on test setup a step changed
  (for example pytest configuration), cannot pass.
- **What it does not prove.** A passing check proves that command passed on
  that candidate, not that every requirement is met.

Each step of a checked flow runs in its own supervised worker under a Linux
subreaper. That is what lets Garuda prove a step's processes are gone after a
Ctrl-C or a crash, and resume it safely ([Recovery](recovery.md)).

## Delegate steps in a checked flow

A [delegate step](research-flows.md), such as the one in the packaged
`research` or `split-build-review` flow, runs in a checked flow only when you
turn it on in your user `~/.agent/garuda.yaml`:

```yaml title="garuda.yaml"
approvals:
  owned_delegate: true
```

```bash
garuda flow run research -t "What changed in EU AI policy this year?" --check "python -m pytest -q"
```

Each lead, worker and citer session then runs in its own supervised worker,
like any checked step, in its own empty scratch directory with the same
guardrail as from a terminal. One evidence record covers the whole step. If
Garuda cannot prove a session's processes are gone, the flow is quarantined
(`flow.cleanup_unproved`). After a Ctrl-C or `SIGTERM`, `garuda flow resume`
runs the step again and keeps the lead turns and workers that had finished. If
the flow's process itself dies during the step, the flow is never continued;
start a new flow.

A delegate step with `mode: edit` (such as `split-build-review`) also needs
`approvals.parallel_edits: true`:

```bash
garuda flow run split-build-review -t "Add a --json flag to export, with tests and docs" --check "python -m pytest -q"
```

Each lead and coder session runs in its own supervised worker in its own copy
of the workspace. Garuda combines their changes into your workspace once, all
or nothing, and only then records the step's evidence, so your checks run on
the combined change. Review rounds run the whole step again the same way, and
the reviewer's approval stays bound to the combined change it reviewed. After a
Ctrl-C or `SIGTERM` while the sessions run, `garuda flow resume` keeps the
finished lead turns and the coders whose changes still apply. If the stop
comes while Garuda is combining, the step is never run again: inspect the
workspace (`git status`) and start a new flow.

Without the setting a checked flow refuses before anything starts with
`flow.delegate_verification_unavailable`. A project file may turn the setting
off, never on.

The same setting lets the dashboard start a research flow, and (with
`approvals.parallel_edits`) `split-build-review`, with or without checks, with
the same supervised sessions; each session's record is also tied to the
dashboard operation that started or resumed it, and the combine writes only into
the folder the dashboard admitted
([Flows in the dashboard](../guides/web-dashboard.md#flows)).

### Lock each copy to its session

By default each lead and coder session of an editing step works in its own
copy, but nothing stops a running session from writing elsewhere, such as into
another coder's copy or the step's progress records. On Linux you can lock each
session to its own copy:

```yaml title="garuda.yaml"
approvals:
  owned_delegate: true
  parallel_edits: true
  confined_copies: true
```

Each session's harness then runs behind two locks, neither needing root:

- its own Linux user, mount and PID namespaces. Inside, every folder is
  read-only except its own copy, its own temporary directory (its `TMPDIR`)
  and its own harness state. Other workers' copies, Garuda's session records,
  `/run/user/<uid>` (your session bus and agents) and other local service
  sockets are hidden, and it sees only its own processes. It cannot open a new
  unix socket, a datagram socket or an `io_uring` instance, so
  `systemd-run --user`, tmux, ssh-agent or Docker cannot act for it;
- a Landlock rule set on top, allowing writes only in those same places.

Its harness state is private: in `~/.claude` (Claude Code) or `~/.codex`
(Codex) each folder or file where the harness keeps sessions, caches and
databases is covered by an empty one of the session's own, while your login,
settings, hooks, plugins and `CLAUDE.md` (for Codex `auth.json` and
`config.toml`) stay your real ones, read-only. Nothing a session writes there
reaches your real folders, and it is deleted with the copy. It can still read
everything else and use the network (TCP and UDP), and it can fill the disk
from its own copy. `/dev/fuse` and `/sys/kernel/debug/tracing` stay writable,
protected by Landlock only.

Files a worker writes inside its paths run later outside the lock, through
your checks or later sessions. A `conftest.py` is one example, and so are
`.claude/settings.json` hooks if the task's paths include `.claude/`. Review
such files as code. As soon as a session's processes are
proved gone, Garuda makes its copy read-only and records a digest of it at
once; the capture and the combine check that digest again and refuse a copy
that changed (`combine.copy_changed`, nothing applied). Each progress record carries a link
of a digest chain whose last link the step's receipt holds: a resume reuses
finished work only from records that prove, and otherwise runs the step again
from the start.

What changes for the sessions: a write outside those places fails with
"Read-only file system". Claude Code then skips saving `~/.claude.json` and
carries on. Another harness gets only its copy and temporary directory. A tool
that writes to a fixed path in `/tmp` instead of `TMPDIR` fails the same way.

A session cannot refresh an expired login inside the lock, because the login is
read-only there and a refreshed one could not be saved:

- **Claude Code** (2.1.330 or later): before each session starts, Garuda runs
  `claude -p /usage` outside the lock. It calls no model. If the login has
  expired or has under five minutes left, Claude Code refreshes and saves it
  itself; otherwise it leaves it alone. Garuda never reads or writes the login.
  Sessions that start together share one run. Garuda waits up to two minutes
  and never stops the command, because a refresh cut off before it is saved
  would log you out.
- **Codex**: nothing is run, because Codex has no refresh that is safe beside
  another Codex process. If its login may have expired, use `codex` once before
  the flow.

If the login still turns out to be expired, or expires while a session runs, the
step stops with the cause `harness.login_expired` and nothing is applied. The
message names the command to run (`claude auth login` or `codex login`). Then
`garuda flow resume` keeps the finished workers and runs the others again.

On macOS, a kernel without Landlock, a host that blocks unprivileged user
namespaces (for example Ubuntu 23.10 or later with AppArmor's default
restriction), or when a harness's state directory and Garuda's sessions folder
or your workspace overlap, the flow is refused before anything starts with
`flow.copy_confinement_unavailable`, never run unlocked.
Turn the setting off to run it as before. A flow run from a terminal without
`--check` is not affected.

## Retries, parallel groups and branching

A checked flow refuses step `retries` (`flow.retries_unsupported`) unless
`approvals.owned_shapes: true` is set in your user `garuda.yaml`. A project
file may turn it off, never on.

```yaml
# ~/.agent/garuda.yaml
approvals:
  owned_shapes: true
flows:
  fix:
    steps:
      - {id: fix, role: coder, outputs: [patch], retries: 2}
```

```bash
garuda flow run fix -t "Fix the failing parser test" --check "python -m pytest -q"
```

With the setting on:

- Each attempt runs as its own supervised worker, with its own closure proof,
  intent, receipt and evidence boundary.
- The next attempt starts only after the previous one is proved closed. An
  attempt whose closure is not proved quarantines the flow and is never retried.
- The checks run once, on the final workspace.
- A `flow resume` keeps the attempt budget and the setting the flow started
  with, even if you changed the setting since.

A dashboard start with checks runs them the same way, and its preview binds the
setting: turning it off after a preview refuses the start. Run parents, queued
background runs and quota recovery still refuse step retries.

### Parallel groups

With the same setting on, a checked flow runs a
[parallel group](defining-flows.md#parallel-groups) instead of refusing it
(`flow.parallel_verification_unavailable`):

```yaml
flows:
  reviewed-fix:
    steps:
      - {id: reviews, parallel: [security, style], outputs: [review]}
      - {id: fix, role: coder, inputs: [review]}
```

```bash
garuda flow run reviewed-fix -t "Fix what the reviewers find" --check "python -m pytest -q"
```

- Each member runs as its own supervised worker, at the same time as the
  others, read-only (an ACP member must be `permissions: readonly` and runs in
  its Docker confinement; the copy tier never applies). Members run in the
  workspace itself, not a snapshot, while the flow holds its exclusive lease;
  if anything changed the workspace anyway the step stops with
  `flow.parallel_changed`, which a checked flow cannot resume.
- Every member's closure is proved before its reply is read; the attempt's one
  evidence boundary comes after all of them. A member whose closure is not
  proved quarantines the flow (`flow.cleanup_unproved`).
- A member refused because its harness is at `max_parallel` waits for a slot
  (up to 10 minutes, or the step's `limits.deadline_min`), then fails as a
  member without a session.
- A SIGTERM or Ctrl-C while members run stops the flow with `flow.interrupted`
  once every member is proved closed; `flow resume` runs the whole group again.
  A group attempt whose flow process died is never continued.

### Branching

With the same setting on (and `flows: {branching: true}` in `settings.yaml`, as
from a terminal), a checked flow runs a flow whose steps route on their results
([`on_result`](defining-flows.md#branch-on-a-step-result)) instead of refusing it
(`flow.branching_unsupported`):

```yaml
flows:
  fix-loop:
    steps:
      - {id: build, role: coder, outputs: [patch]}
      - {id: test, role: tester, inputs: [patch], outputs: [notes],
         on_result: {flow.step_failed: fix}, max_hops: 2}
      - {id: fix, role: coder, outputs: [patch], on_result: {done: test}}
```

```bash
garuda flow run fix-loop -t "Fix the failing parser test" --check "python -m pytest -q"
```

- Every visit is its own attempt: a supervised worker with its own closure
  proof, intent, receipt and evidence boundary. A routed failure stays in the
  evidence, as a retried attempt does.
- Routes, hop counts and `max_hops` are the same as from a terminal. A route
  is taken only on Garuda's own receipt (`done` or a step failure from an
  attempt that ran and settled), never on a refusal. An attempt whose closure
  is not proved quarantines the flow and is never routed.
- The checks run once, after the last visit, on the final workspace.
- A stop and `flow resume` continue the path with the same hop counts and the
  setting the flow started with.
- `flow.max_hops_reached` is final in a checked flow: the checks never run and
  no resume checkpoint is kept, so start a new flow (raise `max_hops` first).
- A flow with a [check step](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail)
  stays refused whatever the setting: its command runs outside any supervised
  worker, with no closure proof and no evidence boundary.

A dashboard start runs it the same way (see
[the web dashboard](../guides/web-dashboard.md)).

## Review approval is bound to the candidate

A reviewer's approval is bound to the build attempt it reviewed, that
attempt's workspace version and the reviewer's receipt. A later build is
never treated as approved by an earlier approval, and a review that ends after
the workspace changed is refused (`flow.review_stale_candidate`). A reviewed
step that finished without such an approval refuses resume with
`flow.review_unresolved`. The approval is still only a review; the checks
decide verification. The reviewer's packet lists the check commands and tells
the reviewer they run after the review and gate the result, so it does not
block on missing test or lint evidence for them (it may mark the requirement
`unverified`).

## Read the verdict

```bash
garuda flow show latest
garuda flow show latest --json
```

```text title="What you should see"
flow plan-only: completed
  verification: failed (user-request)
    check 1: failed, host, exit 1, 0.6s: python -m pytest -q tests
```

`--json` adds `verification`: the verdict (`status`, `authority`, `code`), the
candidate the checks ran against, and per check its `command`, `mode`,
`status`, `exit_code`, `duration_s` and `receipt`. `coverage` says how far the
records were proved (`committed`, `uncommitted`, `not_started`, `none` or
`unreadable`).

## What a checked flow refuses

| Refusal | Why |
|---|---|
| `flow.verification_unavailable` | Not Linux |
| `flow.parallel_verification_unavailable` | The flow has a parallel group and `approvals.owned_shapes` is off ([Parallel groups](#parallel-groups)) |
| `flow.retries_unsupported` | A step sets `retries` and `approvals.owned_shapes` is off ([Retries](#retries-parallel-groups-and-branching)) |
| `flow.delegate_verification_unavailable` | The flow has a delegate step and `approvals.owned_delegate` is off ([Delegate steps](#delegate-steps-in-a-checked-flow)) |
| `flow.orchestrate_unsupported` | The flow has an orchestrate step that cannot run here ([Where it runs](orchestrate.md#where-it-runs)) |
| `flow.copy_confinement_unavailable` | `approvals.confined_copies` is on and this host cannot lock each session to its copy ([Lock each copy](#lock-each-copy-to-its-session)) |
| `flow.branching_unsupported` | A step uses `on_result` and `approvals.owned_shapes` is off ([Branching](#branching)), or the flow has a [check step](defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail) (whatever the setting). A check step is not verification: it never sets the verdict and never satisfies these checks |
| `flow.step_backstop` (quarantine) | A step ran past one hour without `limits.deadline_min` ([Step limits](long-running-steps.md#step-limits)) |

## Merge a checked worktree flow

A checked flow with `isolation: worktree` runs its checks against the
worktree. When it ends, `flow run` prints the merge command:

```bash
garuda sessions merge FLOW_ID --check "python -m pytest -q"
```

It runs the checks again in Docker against the merged tree and publishes the
integration commit without touching your checkout. A checked flow merges only
after its own checks passed (`integration.flow_unverified` otherwise). See
[Worktree isolation and checkpoints](long-running-steps.md#worktree-isolation-and-checkpoints).

## With the native harness

Flow checks run the same way whatever harness runs the steps. The native
loop's own completion checks are separate: they judge whether a native agent
may finish its step, while flow checks decide whether the flow's result is
verified. See
[Budgets and acceptance checks](../harness/budgets-and-checks.md).

## Limits and gotchas

!!! warning "Configured checks apply to every flow"
    Configured `checks:` make every `garuda flow run` checked, including flows
    with parallel groups or retries, which then refuse (both run when
    `approvals.owned_shapes` is on). Remove the key or move the checks to
    `--check` on the runs that need them.

!!! warning "Long steps need a deadline"
    A checked step that may run longer than one hour must set
    `limits.deadline_min`.

!!! note "Usage limits"
    Quota recovery never runs checked flows; a checked flow waits out a Claude
    usage limit itself ([Recovery](recovery.md#usage-limits-in-checked-flows)).

## See also

- How it works: [How checked flows prove the result](../how-it-works/checked-flows.md).
- [`checks`](../reference/configuration.md#checks) and
  [`check_limits`](../reference/configuration.md#check_limits) in the
  Configuration reference.
- [CLI reference](../reference/cli.md#garuda-flow-run).
- [Require checks for every run in this project](../use-cases/teams.md#require-checks-for-every-run-in-this-project).
- [Troubleshooting: checks and verification](../reference/troubleshooting.md#checks-and-verification).

## Next steps

<div class="grid cards" markdown>

-   :material-lifebuoy: **Recovery**

    ---

    What a checked flow resumes after a crash, a Ctrl-C or a usage limit.

    [:octicons-arrow-right-24: Recover a flow](recovery.md#checked-flows-what-resume-accepts)

-   :material-clock-outline: **Long-running steps**

    ---

    Give a checked step a deadline so it can run past one hour.

    [:octicons-arrow-right-24: Set limits](long-running-steps.md#step-limits)

-   :material-source-pull: **Publish a pull request**

    ---

    Push a checked, approved flow as a pull request.

    [:octicons-arrow-right-24: Publish](publish-and-follow.md)

-   :material-view-grid-outline: **Examples gallery**

    ---

    A complete checked flow to copy.

    [:octicons-arrow-right-24: Open the example](examples.md#checked-flow)

</div>
