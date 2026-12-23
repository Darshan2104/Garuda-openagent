# Retries, parallel groups and branching in checked and dashboard flows

**Status: proposed, 2026-12-18.** Design record for
[#1207](https://github.com/Darshan2104/Garuda-openagent/issues/1207). Three
parts, each behind one user-only setting: (1) step `retries` in checked flows,
(2) parallel groups as owned workers in checked flows and dashboard starts,
(3) `on_result` branching in checked flows and dashboard starts.

## Today

| | Checked flow (`--check` or `checks:`) | Dashboard start |
|---|---|---|
| `retries` | refused, `flow.retries_unsupported` | allowed without checks (#810), refused with checks |
| parallel group | refused, `flow.parallel_verification_unavailable` | refused (`starter.parallel_ownership_unavailable` at preview) |
| `on_result` branching | refused, `flow.branching_unsupported` | refused |

The reasons, read from the code:

- **Retries.** A retried attempt settles as a *stopped* receipt that the run
  then walks past. The checked run's final coverage check
  (`FlowRunner._run`, before `_evidence.finalize`) compares the attempts on
  disk with `done` (only the attempts that settled `done`) plus the attempts a
  resume inherited. A retried attempt is in neither, so a checked run that
  retried would end in `flow.evidence_incomplete`. Nothing else in the attempt
  path is unowned: `_run_step` already proves each attempt's closure and takes
  its evidence boundary before its receipt.
- **Parallel groups.** `_run_group` launches every member in-process, on a
  detached snapshot, concurrently: no owned worker, no subreaper closure, no
  evidence boundary, and its receipt has no `session_id` or `closures`, so
  coverage could not verify it.
- **Branching.** `_run_branching` runs every visit as an ordinary attempt, but
  a routed failure is a stopped receipt the run walks past (the same coverage
  gap as a retry), and a check step (#1138) runs its command outside any owned
  worker.

## Guarantees every part must keep

1. **Two journal entries per attempt**: one intent, one receipt; sessions
   inside an attempt never journal.
2. **Closure proof before evidence**: an attempt's evidence boundary (and any
   read of a session's reply) comes only after every process it launched is
   proved gone (`linux-subreaper`, ECHILD) and the closure is bound to this
   flow, step, attempt, parent lease owner and workspace (`_closed_step`).
3. **Approval bound to the exact candidate**: a reviewer's approval names the
   reviewed attempt, its workspace versions and the review packet's
   `packet_digest` (`_review_loop`, `_review_approved`); a later candidate is
   never approved by an earlier approval; review independence is unchanged.
4. **Unproved closure quarantines and is never retried or routed**: the
   heartbeat stops, the lease stays quarantined, the intent stays without a
   receipt (or gets a `quarantined` receipt), the flow is quarantined
   (`flow.cleanup_unproved`), and nothing runs again from it.
5. **Checks run once on the final workspace**: `_finalize_verification` runs
   the flow's checks once, after every step, retry, route and review settled,
   under the same lease.
6. **Resume uses the recorded settings**: a resume never re-decides from the
   live setting what the flow started with.

Also kept: read-only steps change nothing; text from an agent never gains
authority (results and routes come from Garuda's receipts); `garuda run`, the
SDK and the ACP server are unchanged; an unchecked CLI flow is unchanged.

## The setting

`approvals.owned_shapes`, a boolean in the user `~/.agent/garuda.yaml`, off
unless set true. A project `garuda.yaml` may turn it off, never on
(`config.project_widening`), exactly like `approvals.owned_delegate`. It is
**not** part of `flows.protections` and is not read from `settings.yaml`.
Branching still needs `flows: {branching: true}` in `settings.yaml` as today.

With it off, every refusal in the table above is byte for byte today's: same
code, same message, same step, raised at the same point (`flow.retries_unsupported`
and `flow.branching_unsupported` before the lease; the parallel refusal inside
`_run_group`; the dashboard's preview blockers), and the dashboard envelope and
its digest are unchanged.

**Which runs it admits.** A checked CLI flow (`garuda flow run --check` and its
`flow resume`, including crash continuation) and a dashboard flow start or
owned resume (`owned_flow`: an operation binding, `launch_kind: flow`, no
queued background admission), checked or not. A run parent, a queued
background run and a quota-recovery continuation refuse exactly as today
whatever the setting says. An unchecked CLI flow never needed it.

**Recorded on the flow.** When the setting admits at least one of the three
shapes for a run, `_begin` records `flow_owned_shapes: true` in the flow's
(protected) meta. Every resume (checked, crash continuation, owned) reads that
recorded value, never the live setting (guarantee 6), as `flows.protections`
does. A dashboard start's authority envelope also carries
`flow.owned_shapes: true` when it admitted a shape, so its digest binds the
setting: turning it off after a preview refuses the start, and an owned resume
whose recompiled authority no longer matches refuses before its lease
(`flow.resume_record_mismatch`), as for `owned_delegate`.

## Part 1: retries in checked flows

**Admission.** With the setting on, `retries_refused` stops refusing a checked
CLI flow or a checked dashboard flow; run parents, queued runs and quota
recovery keep refusing. The dashboard authority (`_owned_shape_blockers`)
admits the same, and `_retries_refused()` (which the `flows.protections`
read-only retry default consults) follows it, so with both switches on a
checked flow also gets the switch's default read-only retries; the meta's
`protections_applied` says so.

**Attempts.** Unchanged code path: `_run_with_retries` calls `_run_step` once
per attempt. In a checked flow every attempt is its own owned worker with its
own capability (`lease.delegate("<flow>:<step>:<attempt>")`, revoked on every
exit), its own intent, its own bound closure, its own evidence boundary and
its own receipt.

- *Guarantee 1*: one `_run_step` call per attempt writes one intent and one
  receipt; the retry loop adds nothing to the journal.
- *Guarantee 2, and "the next attempt starts only after the previous one is
  proved closed"*: `_run_step` writes the receipt only after `_closed_step`
  verified the closure and `_evidence.boundary` published the boundary; the
  retry loop sees the attempt's stop only after that receipt is durable, so
  attempt *n+1*'s intent always follows attempt *n*'s proved closure and
  boundary.
- *Guarantee 4*: an unproved closure raises `flow.cleanup_unproved` before any
  receipt exists; it is not in `RETRYABLE_STOPS`, and the loop retries only an
  attempt whose receipt exists. The same holds for `flow.evidence_unavailable`,
  a `quarantined` receipt (`_quarantine_start_refusal`,
  `_quarantine_failed_turn`), `flow.interrupted`, liveness, quota, infra-wait
  and settled-refusal stops: none is retried.
- *Evidence covers every attempt*: the runner keeps every attempt it settled
  and walked past (a retried attempt) and the final coverage check compares
  the attempts on disk with `done`, the inherited attempts and these. Each is
  verified by `_evidence_coverage` like any stopped checked attempt: its closure
  (bound as above) and its boundary digest. Every code in `RETRYABLE_STOPS` is
  already a `RESUMABLE_CHECKED_STOPS` code. The stop checkpoint digest covers
  every receipt, retried ones included, so a resume re-proves them.
- *Guarantee 3*: `retries` stays refused at load on a reviewed step and on a
  reviewed flow's terminal reviewer (#810), so a retry never re-runs a reviewed
  candidate or a reviewer; the approval binds the reviewed step's own attempt
  and `packet_digest`, which a retried earlier step does not change.
- *Guarantee 5*: unchanged; the checks run once after the step list.
- *Guarantee 6 and the budget*: attempts are numbered from the recorded
  receipts and the budget is the step's total attempts, as from a terminal: a
  resume after the retries ran out runs the step once more and never retries
  it again. A crash-continued attempt counts toward the budget.
- *Briefing*: a retried checked attempt is briefed exactly like an unchecked
  one (the same `_run_with_retries`), so a later change to the retry note or
  brief (#1213) applies to both.

**Stop and resume.** A SIGTERM or Ctrl-C during attempt *n* settles it as
`flow.interrupted` (its closure proved under the signal) with a checkpoint;
`garuda flow resume` (or the dashboard's Resume) runs attempt *n+1* under the
original checks, inside the remaining budget.

## Part 2: parallel groups as owned workers

**Admission.** With the setting on, `_run_group` in an admitted owned run (see
"Which runs it admits") runs the owned path below instead of refusing; any
other owned run keeps today's `flow.parallel_verification_unavailable`. The
dashboard authority admits a group with the setting on: each member role is
scoped against the dashboard ceiling as a no-edits role and listed in the
envelope's `steps`, and the envelope carries `flow.owned_shapes: true`.

**Members.** Each member is an owned worker launched through the shared owned
launcher (`launch_owned_step`), concurrently, with:

- launch id `<step>:<role>` (so its closure, its launch record
  `flow/launches/<step>:<role>-<attempt>.json` and its capability
  `lease.delegate("<flow>:<step>:<role>:<attempt>")` name the member), revoked
  on every exit;
- `no_edits: true`: an ACP member is a `permissions: readonly` role (checked
  first, as today) and runs in its Docker confinement, a native member runs
  `readonly`; the separated tier never applies to an owned run (as for any
  owned step);
- no approval handler: every ask is denied, as the in-process group's
  `deny_all` does;
- the workspace itself, not a snapshot. An owned worker's control channel
  requires its workspace to be the one its capability lends (`RoleControl`),
  and the only owned route to another directory (`_delegate_scratch`) admits
  editing ACP delegate sessions only. Running in the workspace keeps that check
  intact and needs no new owned-worker code. It is safe because the flow holds
  the workspace's mutating lease exclusively (nothing else writes while the
  members run), every member is read-only, and the source guard (`NoEditsGuard`,
  taken before the first launch) still stops the step with
  `flow.parallel_changed` if anything changed it.

A member refused for harness capacity before its worker started waits for a
slot like a delegate session (`delegate._CapacityWait`, `CAPACITY_WAIT_SEC`,
bounded by the step's `deadline_min`), then fails as a member without a
session; it never quarantines.

- *Guarantee 2*: each member's closure is verified with `_closed_step`
  (`session_step="<step>:<role>"`, the member binding below) as soon as its
  launch returns and before its reply is read; the attempt's one evidence
  boundary is taken after every member closed and after the source check
  (`delegate._owned_boundary`, reused).
- *Member binding* (reusing #1172's `_closed_step`): the closure names the
  member's launch id, this flow, this attempt and the parent lease owner; its
  `workspace_identity` is the flow's workspace (for a dashboard flow the
  operation's admitted identity, the existing check); an ACP member's closure
  must also prove its containers absent (`confinement`, the same proof a
  no-edits owned role step gives). It has no scratch identity, so
  `_delegate_binding` does not apply.
- *Guarantee 4*: a member whose closure is unproved, or whose launch raised
  without proof (`RoleRefused` without `harness_closed`, `StepCleanupUnproved`,
  `CleanupUncertain`, any other error), stops the heartbeat and stops the flow
  `flow.cleanup_unproved` with the attempt's intent unsettled: no receipt, a
  quarantined flow, no resume. A group is never retried (load refuses `retries`
  on a group) and never routed (load refuses a group in a branching flow).
- *Guarantee 1*: one intent and one receipt per group attempt; members never
  journal.
- *Evidence covers every member*: the receipt adds `closures`, one entry
  `{label: <role>, session_id, closure}` per launched member (and
  `interrupted: true` for a member closed under a signal). Coverage
  (`_evidence_coverage`) chooses the group check by the step's definition (a
  `parallel` step), never by a receipt field: every entry is verified with the
  member binding, no session appears twice, every member's `session_id` has the
  entry with its own role as label, and a member without a session is accepted
  only as a failed one with no outputs (refused before its worker started). A
  stopped group attempt is covered like a stopped delegate attempt: a
  resumable checked code, or a typed refusal (`_delegate_refusal`).
- *Guarantee 3*: a group is never a reviewed step or a terminal reviewer
  (refused at load); its members' outputs are inputs to later steps, and a
  later reviewed step's approval binds that step's own candidate and
  `packet_digest`.
- *Guarantee 5*: unchanged.
- *Guarantee 6*: recorded setting, as above.

**Stop and resume.** A SIGTERM or Ctrl-C while members run: each member's
owned worker closes its tree and reports a cancelled closure, which is verified
and recorded as it arrives (as `delegate._Delegate._prove_closure` does). When
every launched member's closure is proved and the run can settle an
interruption (`delegate._settles_interruption`: a checked flow with its
evidence, or a dashboard flow without checks), the attempt settles as
`flow.interrupted` with its closures and boundary, and a resume runs a new
attempt of the whole group (no member is reused). Otherwise the cancellation
stands and the intent stays unsettled (`flow.interrupted_unsettled` on resume).

**Crash.** A group attempt runs several owned workers and has no single launch
record, so crash continuation never continues it: `crash.prove` refuses it
explicitly (as a delegate attempt), and `_settle_crashed` already refuses a
`parallel` step.

## Part 3: branching in checked flows and dashboard starts

**Admission.** With the setting on, a flow with `on_result` runs in an admitted
owned run (above); quota recovery still refuses. A flow with a **check step**
stays refused with today's code and message: a check step's command runs under
the lease but not in an owned worker, so there is no subreaper closure and no
evidence boundary for it (guarantees 2 and 5), and a check step's pass or fail
is not verification. The dashboard authority admits the same and binds
`flow.owned_shapes: true`.

**Visits.** `_run_branching` is unchanged: every visit is a new attempt
through `_run_with_retries` / `_run_step` (owned) or a whole `_review_loop`, the
results are Garuda's own (`done` or a `ROUTABLE_STOPS` code of an attempt that
launched and settled, never a refusal), and the hop limits are the same
(`max_hops` per step, `branching.MAX_HOPS`).

- *Guarantee 1, 2*: each visit is an ordinary owned attempt.
- *Guarantee 4*: a route is taken only from a settled receipt; an unproved
  closure has no receipt and `flow.cleanup_unproved` is not routable, so it is
  never routed (nor retried).
- *Evidence covers every visit*: a routed failure is walked past like a
  retried attempt, so it joins the same set the final coverage check adds;
  every `ROUTABLE_STOPS` code is a `RESUMABLE_CHECKED_STOPS` code.
- *Guarantee 3*: a reviewed step reached again runs its whole review loop; its
  new approval replaces the earlier one and binds the new candidate's attempt,
  versions and `packet_digest`; `flow.review_stale_candidate` and independence
  are unchanged.
- *Guarantee 5*: the checks run once, after `_run_branching` returns, on the
  final workspace: never per visit, never on an intermediate candidate.
- *Guarantee 6*: the cursor, hop counts and path (`flow_branch`) are in the
  flow's protected meta and a resume continues from them, as today.

**Stop and resume.** An interrupted visit settles `flow.interrupted`, its path
entry is recorded and the checkpoint taken; a resume runs that step as its
next attempt with the same hop counts. `flow.max_hops_reached` is a final stop
in a checked or dashboard flow (it is not a resumable checked stop, and raising
`max_hops` changes the flow definition, which a checked resume refuses).

## Not covered (stays refused)

- Quota-recovery continuations, run parents and queued background runs: every
  part (their records assume one attempt or recorded stops).
- Check steps in checked or dashboard flows (Part 3, above).
- Crash continuation of a group attempt (Part 2, above).
- Parallel or delegate steps in a branching flow, retries on a routing step:
  refused at load, unchanged.

## Tests (each part)

With the setting off, each mode's refusal is byte-identical (code, message,
step, nothing started). With it on: the shape runs to verification; an
unproved closure quarantines and is never retried or routed; a stop and a
resume in the middle of the shape work (CLI and dashboard); approval stays
bound to the exact candidate; the journal has exactly two entries per attempt;
the checks run once. Engine tests use the fake owned launcher that publishes
the closures a real worker would (as `tests/test_flow_owned_delegate.py`).
