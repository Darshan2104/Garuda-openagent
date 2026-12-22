# How checked flows prove the result

A checked flow runs every step in a worker Garuda owns, proves each worker's
whole process tree is gone, records exactly what changed, and only then runs
your checks against that exact result.

```mermaid
flowchart TD
    admit["Admission<br/>checks frozen, baseline taken"] -->|each step| worker["Owned worker<br/>under a subreaper"]
    worker -->|worker ends| closed{"Whole process<br/>tree gone?"}
    closed -->|proved| boundary["Evidence boundary<br/>what changed so far"]
    closed -->|not proved| quarantine["Quarantine<br/>lease kept"]
    boundary -->|more steps| worker
    boundary -->|last step| pin["Pin the candidate"]
    pin -->|one by one| checks["Run your checks"]
    checks -->|workspace unchanged| verdict["Verdict<br/>passed or failed"]
    checks -->|workspace moved| invalid["Invalidated"]
    click admit "../../workflows/checked-flows/" "Checked flows (how-to)"
    click quarantine "../../workflows/recovery/" "Recovery"
    click verdict "../../workflows/checked-flows/" "Read the verdict"
    click boundary "#step-4-evidence-boundaries" "Evidence boundaries"
```

## In one paragraph

A flow started with `--check` does not trust that a step is over when its
harness returns. Each step runs in a worker that Garuda owns, and the step
counts as finished only when the operating system reports that no process
started by it is left. After every step Garuda records what changed. At the
end it fixes a fingerprint of the workspace, runs your check commands against
exactly that state, and reports a verdict. If any of this cannot be proved,
the flow stops and keeps the workspace locked instead of guessing.

**In brief**

- `garuda flow run ... --check COMMAND` makes a flow *checked*. It needs Linux
  and a Git workspace.
- Each step attempt runs in an *owned worker* under a Linux subreaper. The
  attempt counts as finished only when the subreaper reports that no process
  in its tree is left.
- After each attempt Garuda writes an evidence boundary: what changed since
  the flow's baseline. At the end these form one manifest of every changed
  path.
- The checks run one by one against a pinned *candidate* (a fingerprint of the
  workspace). If the workspace moves, the check is invalid, not passed.
- A review approval is bound to the exact candidate it reviewed. Review and
  verification stay separate verdicts.

## The problem it solves

An ordinary flow trusts that a step is over when its harness returns. Coding
agents start servers, test watchers and background shells. If one of them
outlives the step, it can still edit files while your tests run, and a
"passed" result would describe a workspace that no longer exists.

A checked flow answers three questions before it reports a verdict:

1. Is every process that could write the workspace gone?
2. What did the flow change, across every attempt, including failed ones?
3. Did the checks run against the exact state that the steps left behind?

If any answer is unknown, the flow does not guess. It stops and keeps the
workspace quarantined.

## Step 1: admission

```bash
garuda flow run plan-build-review -t "<task>" --check "pytest -q"
```

`garuda/flows/service.py` freezes the check request before the flow starts:
the `--check` commands (authority `user-request`), plus checks from your
`garuda.yaml` (`user-config`) or a project file you trusted
(`trusted-project`), each with the identity of the bytes it came from. The
checks are bound to that request; they are not looked up again later.

Then the engine (`garuda/flows/engine.py`) takes a *mutating* workspace lease
for the flow session, because host checks can write. It starts the lease
heartbeat and captures the flow's baseline into a private evidence directory,
`<flow session>/flow/evidence/` (`garuda/workspace/flow_evidence.py`). The
baseline must be an attributable Git baseline; without one, verification is
refused.

Owned execution needs the Linux pieces described below. On another platform
the flow stops with `flow.verification_unavailable` before any step or check
runs.

## Step 2: each step runs in an owned worker

For a checked flow (and for a flow started from the dashboard), every step
attempt goes through `garuda/runtime/owned_role.py`:

```mermaid
sequenceDiagram
    participant P as Flow parent
    participant S as Subreaper
    participant W as Role worker
    P->>S: start supervisor process
    S-->>P: ready (pid, start identity)
    P->>P: record launch intent
    P->>S: activate role worker
    S->>W: spawn (native harness or ACP harness)
    W-->>P: lease actions over a private control channel
    W-->>S: exits
    S->>S: signal and reap the tree until ECHILD
    S-->>P: terminal record (outcome, cleanup)
    P->>P: verify bound closure, write receipt
```

The pieces:

- **The subreaper.** `garuda/runtime/process_worker.py` marks itself a *child
  subreaper* with `prctl`. Any descendant that is orphaned, even one that
  left its process group, is re-parented to it instead of escaping to init.
  It also asks the kernel to send it `SIGTERM` if its own parent dies.
- **Authorize, then launch.** The supervisor reports `ready` with its pid and
  start identity. The parent records the launch phase (`prepared`, then
  `activating`) before it sends the worker command, so a crash at any point
  leaves a record that says a process may exist.
- **The worker.** The role worker (`garuda/runtime/role_worker.py`) runs the
  role once, native or ACP. It holds no lease authority of its own: every
  lease action goes back to the parent over a private control channel
  (`garuda/runtime/role_control.py`). A read-only ACP role additionally runs
  in a Docker container whose lifetime the parent also owns. The separated
  tier (`readonly_without_docker: copy`, a throwaway copy on the host instead
  of a container) is never used here: `FlowRunner._separated` in the engine
  leaves it out for a checked or owned flow, which keep requiring Docker.
- **Closing the tree.** When the worker ends (or the step is cancelled), the
  subreaper sends `SIGTERM` and then `SIGKILL` to its remaining children and
  reaps them until `waitpid` reports `ECHILD`: no children left. Only then
  does it emit its `terminal` record with
  `{"backend": "linux-subreaper", "echild": true}` as its cleanup evidence.

The supervisor also has a backstop timeout: the step's deadline plus 600
seconds, or 3,600 seconds for a step without a deadline. A worker that
outlives it is killed and the step stops with `flow.step_backstop`.

## Step 3: the parent checks the closure

The worker's result comes back with a *bound closure*: the request digest, the
step session id, the flow session id, the step id and attempt, the parent
lease owner (pid, start identity, process group, epoch), the workspace's
device and inode, and the supervisor's terminal record. The parent compares
every field with what it expects. Any mismatch, or a missing record, stops the
flow with `flow.cleanup_unproved`.

This is where quarantine comes from. When cleanup cannot be proved, the
parent stops its lease heartbeat but keeps the lease. No other mutating
session can take the workspace until `garuda runtime recover` proves the
processes gone.

A worker that died without a result is different. The subreaper still
reported `ECHILD`, so nothing in its tree can write. That attempt is a failed
step with a receipt, not a quarantine.

If the flow's own process is killed mid-step, `garuda flow resume` settles the
interrupted attempt only when it can prove the supervisor, the worker command
and every descendant dead (`garuda/flows/crash.py`). It then records the
attempt as `flow.interrupted` and runs the step again as a new attempt. If any
fact is uncertain, nothing is written and the attempt stays quarantined.

### Delegate steps

A delegate step (a lead that hands tasks to parallel workers) runs in a
checked flow only with `approvals.owned_delegate: true` in your user
`garuda.yaml`; without it the flow refuses before anything starts with
`flow.delegate_verification_unavailable`. Every lead, worker and citer session
is then its own owned worker with its own bound closure, verified before its
reply is read, and the attempt gets one evidence boundary after every session
closed. A delegate step with `mode: edit` also needs
`approvals.parallel_edits: true`: each session works in its own copy, Garuda
combines the changes once under the flow's lease, and the boundary is taken
after that apply, so your checks cover the combined change. With
`approvals.confined_copies: true` (Linux), each editing session's harness is
also locked to its own copy by user, mount and PID namespaces plus a Landlock
rule set (`garuda/runtime/copy_confinement.py`); where that cannot be set up
the flow refuses with `flow.copy_confinement_unavailable`, never runs
unlocked. The step-by-step account is in
[How a flow runs, step by step](flow-engine.md#5-delegate-steps).

## Step 4: evidence boundaries

After every settled attempt, including failed ones and reviewer attempts, the
engine writes an *evidence boundary*: the full set of paths changed since the
flow's baseline at that moment. A supervised read worker writes it while the
parent still holds the lease.

When the last step settles, the engine checks that every step attempt in the
journal has a boundary, then joins them into one manifest. The manifest keeps
two lists:

- the *cumulative* changed set: every path any attempt changed, even if a
  later attempt restored it;
- the *final* changed set: what differs at the end.

The manifest is bounded to 100,000 paths and 16 MiB. A missing attempt, an
unreadable segment or an overflow means incomplete evidence, and the flow
stops with `flow.evidence_incomplete` or `flow.evidence_unavailable` instead
of checking. The flow's metadata shows the first 200 paths of each list with
the total and a `complete` flag, so a cut list never claims to be whole.

The cumulative set matters for test infrastructure. If any attempt touched,
for example, `conftest.py` for a pytest check or `package.json` for
`npm test`, that check's receipt is `unverified` with
`verification.test_infra_changed`, even if a later attempt put the file back.

## Step 5: the check phase

`_finalize_verification` in the engine pins the *candidate*, a fingerprint of
the workspace's HEAD, status and dirty files. It writes a phase intent
(`verification-phase.json`) before any check starts. Then `AcceptanceRunner`
(`garuda/core/acceptance_runner.py`) runs the checks in order, under the same
lease and heartbeat. For each check:

1. Probe the workspace. If its fingerprint is not the candidate, the phase
   ends with verification `invalidated` and the code
   `verification.candidate_changed`.
2. Evaluate the command against the effective check permission ceiling. A
   refused command gets a `refused` receipt and does not run.
3. Record `prepared`, start a fresh subreaper, record `launch-authorized`,
   probe again, then run the command (on the host, or in Docker for a
   `mode: docker` check).
4. After it exits and its tree is reaped, probe again. A check that changed
   the tree gets a `void` receipt, and the phase ends `invalidated` with
   `verification.check_changed_tree`.
5. Write the receipt: exit code, a bounded and redacted output tail, the
   supervisor and command identities, and the cleanup evidence.

Each check has a time limit, `check_limits.timeout_sec` (900 seconds by
default), and the whole phase has `check_limits.phase_timeout_sec` (3,600
seconds by default).

Receipts become one verdict (`garuda/core/acceptance.py`):

| Verification | When |
| --- | --- |
| `passed` | Every acceptance check ran and passed. |
| `failed` | At least one acceptance check failed. |
| `invalidated` | A check was `void` or `unverified`, or the candidate or check authority changed during the phase. |
| `unavailable` | No acceptance check could count. |

Finally the runner commits the result (`verification-commit.json`) and the
engine publishes the flow's terminal state, with the receipts and the commit,
in one metadata update. The lease is released last. If anything fails after a
check may have launched, the flow keeps quarantine rather than claim the check
never ran.

## Review approval is bound to the candidate

A reviewed step (`review: {by: reviewer, max_rounds: N}`) gives its reviewer
a *review packet* (`build_packet` in `garuda/flows/review.py`). The packet
names the candidate: the reviewed step, its session, attempt, and the
workspace version before and after it. A SHA-256 digest covers the whole
packet. The packet also says, in its own `checks` field, that acceptance
checks run separately after review and that a review is not verification;
in a checked flow it also lists the check commands (redacted, without their
environment) and tells the reviewer they gate the result and need no evidence.

The binding is enforced at two points:

- **When the review returns.** If the workspace version after the reviewer's
  attempt differs from the candidate it was shown, the flow stops with
  `flow.review_stale_candidate`. The reviewer saw something that no longer
  exists, so its verdict is not an approval.
- **On resume.** A recorded approval counts only if it matches this exact
  build attempt, session and workspace version, the reviewer's receipt, the
  review policy, and a last history entry that approved the same packet
  digest. Otherwise the resume does not treat the step as reviewed.

So a checked flow can end with both verdicts, and they never stand in for
each other: `review_approved` with `failed` verification is a real and
visible outcome.

## Why it works this way

- **Cleanup must be proved, not assumed.** A harness returning says nothing
  about the processes it started. The subreaper turns "the step is over" into
  a kernel fact (`ECHILD`). Where that fact is missing, quarantine is the
  only safe answer.
- **Evidence must cover the whole flow.** Checking only the final diff would
  miss an attempt that edited test infrastructure and then put it back. The
  cumulative manifest keeps that history.
- **A verdict describes one exact state.** Pinning the candidate, probing it
  around each check, and binding review approval to a packet digest mean that
  a "passed" or an "approved" always refers to the workspace you actually
  have.
- **Crash-safe records.** Intent is written before every launch and the
  terminal record after it, so after a crash Garuda can tell "never started"
  from "may still be running".

These guarantees are about cooperating processes on one Linux host. The
subreaper owns a process tree; it is not a sandbox. Work handed to an
existing daemon is outside the tree, and the fingerprint covers the Git
workspace, not the whole machine.

## Next steps

<div class="grid cards" markdown>

-   :material-timer-sand: **Next explainer: long steps**

    ---

    How one step keeps a harness working for hours: continue, rotate to a fresh session, or pause.

    [:octicons-arrow-right-24: How one step runs for hours](long-steps.md)

-   :material-shield-check-outline: **Run a checked flow**

    ---

    Add `--check`, write check entries, read the verdict and see what a checked flow refuses.

    [:octicons-arrow-right-24: Checked flows](../workflows/checked-flows.md)

-   :material-lifebuoy: **Recover after a stop**

    ---

    What a checked resume accepts, crash continuation and how to release a quarantine.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

</div>

Also: [How a flow runs, step by step](flow-engine.md), [How agents hand work to each other](handoff.md) and [How workspaces isolate commands](workspaces.md).
