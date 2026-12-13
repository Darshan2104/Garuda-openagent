# Owned delegate steps (checked flows and dashboard starts)

**Status: parts 1 and 2 implemented, 2026-12-13.** Design record for
[#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172). Part 1
runs a `delegate` step with `mode: research` in a checked CLI flow; part 2 runs
one with `mode: edit` (`split-build-review`) there too. Part 3 (dashboard
starts) is planned below; until it lands, every dashboard start keeps today's
refusal.

## Problem and constraints

A `delegate` step runs a lead, parallel workers and an optional citer, each a
fresh harness session. Before this change every session ran in-process, so an
owned flow (a checked `garuda flow run --check` or a dashboard start) refused
the step with `flow.delegate_verification_unavailable`: nothing proved each
session's process tree closed before evidence was taken.

The owned path keeps the guarantees of the
[verification ownership design](2026-10-08-flow-verification-ownership-design.md)
and the [owned one-click starts design](2026-10-08-owned-one-click-flow-starts-design.md):
a step's worker tree is proved closed (Linux subreaper, ECHILD) before its
evidence; exactly two journal entries per attempt; one writer per workspace;
uncertain state is quarantined, never replayed. macOS keeps refusing checked
runs earlier with `flow.verification_unavailable`.

## Flag

`approvals.owned_delegate`, a boolean in the user `garuda.yaml`, off unless set
true. A project `garuda.yaml` may turn it off, never on
(`config.project_widening`), the same pattern as `approvals.parallel_edits`
and `approvals.signoff_steps`. With it off, or for any owned flow part 1 does
not cover, the engine refuses before the flow session, its lease or any step
exists, with the same code and message as before
(`FlowRunner._owned_delegate_gate`). The flag is not in `needed_settings`:
`research` and `split-build-review` still run from a terminal without it.

Part 1 admits exactly: a checked CLI flow (`verification_cli_checks` set, no
dashboard operation, no queued background admission, no run parent, no quota
recovery) whose delegate steps all have `mode: research`. A checked flow with a
`mode: edit` step refuses with the same code and a message naming the setting's
current scope.

## Sessions as owned workers

Each lead, worker, citer and repair session launches through the shared owned
launcher (`garuda.runtime.owned_role`), exactly as an owned role step does,
with three differences:

- **Its own capability.** The parent lends its workspace lease to each session
  with `lease.delegate("<flow>:<step>:<label>:<attempt>")`, revoked when that
  session returns. The launch id is `<step>:<label>` (`research:lead-1`,
  `research:r1-eu`, `research:citer`), so the closure, the launch record
  (`flow/launches/<step>:<label>-<attempt>.json`) and the capability all name
  the session. Capacity is drawn per session from the parent as for a role
  step; a capacity refusal happens before any worker starts and keeps the
  round's capacity wait.
- **Its scratch directory.** The session's working directory stays its empty
  scratch directory under the flow's private directory. The owned request marks
  it `delegate_session`; the parent's role control keeps the lent workspace as
  its authority but gives the worker the scratch directory as its lease
  workspace. `execute_owned_role` refuses a delegate session whose directory is
  not exactly its own scratch directory
  (`<flow>/delegate/<step>-<attempt>/<label>` for the launch `<step>:<label>`
  of that attempt: never the flow's receipts, evidence or another session's
  scratch), or that is not an ACP session without `no-edits`.
- **Its guardrail.** The forced ask-before-change mode, no `approvals.allow`,
  no approval handler (every ask is denied) and, for a worker, the approved
  `fetch` kind travel in the owned request (`approve_kinds`). The workspace
  manifest check before and after the step and the empty-scratch check are
  unchanged.

A session returns to the delegate loop only after its bound closure is
verified (`FlowRunner._closed_step` with the session's launch id). An unproved
closure stops the heartbeat (the lease stays quarantined) and the flow stops
`flow.cleanup_unproved` with the attempt's intent unsettled. A refusal before a
worker started (`prepare_owned_step`) is a failed session with the refusal's
code and no session, as an in-process harness's proved start refusal is.

## Evidence and journal: per attempt, closures per session

The journal still has exactly one intent and one receipt per attempt; sessions
never journal. The evidence boundary is also **per attempt**: one boundary,
taken after every session of the attempt closed and after the workspace
manifest check. A research attempt never writes the workspace, so its segment
records that (or catches a session that did, which also stops the step
`flow.no_edits_changed`).

Closures are **per session**. The receipt adds `closures`: one entry per
launched session, `{label, session_id, closure}` (and `interrupted: true` for
a session closed under a signal). Coverage (`_evidence_coverage`) verifies
every entry against the parent's ownership snapshot and binds every member to
its own session's closure: the closure's label is the member's label, and the
label's kind (`lead-<k>`, `r<k>-<task>`, `citer`, each with its repair) names
the member's role. A member reused from an earlier attempt must name an earlier
attempt of the same step whose receipt holds that session's closure under the
same label (or its repair's), following that attempt's own reuse. A member
without a session is accepted only as a failed one with no outputs (a session
refused before it started); a forged or emptied session id is refused. A lead's or citer's typed refusal and
`flow.tasks_invalid` are resumable checked stops like a plain step's.

## Interrupts, resume and crashes

- **SIGTERM or Ctrl-C.** Each running session's owned worker closes its tree and
  reports a cancelled closure; each session whose closure is proved has its
  step-session record settled `cancelled` (as a plain owned step's is), whether
  or not the attempt then settles. When every session the attempt launched has a
  proved closure, the attempt settles as a stopped `flow.interrupted` receipt
  with its closures and boundary; the flow records its resume checkpoint and
  `garuda flow resume` runs a new attempt, which reuses the settled lead turns
  and workers from the progress file (same context digest) and runs only what
  is missing. If any session's closure is unproved, the cancellation stands,
  the intent stays unsettled and the flow is never resumed past it
  (`flow.interrupted_unsettled`).
- **A crash of the flow's process.** A delegate attempt has several owned
  sessions and no single launch record, so crash continuation
  (`garuda.flows.crash.prove`) refuses it explicitly: it stays quarantined and
  `flow resume` says so. `_settle_crashed` refuses a delegate step as well.
- **Resume admission.** A resume re-reads the flag: turned off since the run,
  the resume refuses before its lease.

## Where the checks run

Unchanged: after every step, under the same lease, on the final candidate
(`_finalize_verification`). In edit mode (part 2) the combined patch is applied
inside the step, so the checks run after the combine, on the combined result.

## Part 2: edit mode, checked from the CLI

The gate admits an editing delegate step on the same terms (a checked CLI flow
with the flag on; `approvals.parallel_edits` is still needed and still checked
first, at load). `run_edit` launches each session through the same owned
wrapper as research mode:

- **Sessions.** Every lead, worker and repair session is an owned worker with
  its role's own plan (permissions, harness mode, `approvals.allow`; no
  approval handler, so an ask the role does not approve is denied), borrowing
  the flow's lease through its own capability, revoked on every exit. Its
  directory is its own copy, `<flow>/copies/<32 hex>/work`, which the attempt's
  progress file records for that session (`copy` row: label, attempt, name)
  before the copy exists; `execute_owned_role` accepts the copy only when that
  record names it. A session's closure is verified before its reply is read or
  its copy captured.
- **One writer.** Sessions write only their copies. The combine stays the
  parent's own work under the flow's mutating lease: proved
  (`prove_combination`), then one `combine: applying` record, one
  `apply_combination`, one `combine: applied` record (`garuda.flows.combine`,
  unchanged, including `CombinePartial`).
- **Evidence.** Still one intent, one receipt and one evidence boundary per
  attempt; the boundary is taken after the apply, so its segment and the
  flow's checks cover the combined change. The receipt adds `closures` as in
  research mode, and coverage binds them to the members the same way.
- **Interrupts.** A provably closed interrupt while the sessions run settles
  as `flow.interrupted` with `combine.status: not_applied`; a resume reuses the
  settled lead turns and the done workers whose stored patches prove again. A
  cancellation after the sessions settled (the workspace check, the proof, the
  apply) leaves the intent without a receipt (`flow.interrupted_unsettled` on
  resume), and `flow.delegate_combine_recorded` refuses any later attempt
  after `applying`. A failure to publish the boundary after the apply stops the
  heartbeat and leaves the intent without a receipt: quarantined, never rerun.
  A crashed attempt is never continued (as in part 1).
- **Review rounds.** The review loop is unchanged: each round runs `run_edit`
  again (all owned sessions), the reviewer is an ordinary owned step, its
  approval is bound to the round's `packet_digest`, a workspace that moved
  after the combine is `flow.review_stale_candidate`, and the reviewer must be
  independent of the lead and the worker (`flow.review_not_independent`). A
  checked resume additionally refuses a workspace changed between steps.

## Later parts

- **Part 3: dashboard starts.** The authority check (`scenarios/authority.py`)
  and the web listing stop reporting the shape refusal when the flag is on;
  the owned gateway passes its approval broker (denying the lead's asks as
  today), its ceiling and its operation binding, and each session's closure is
  bound to the operation's workspace identity, which a scratch directory does
  not have, so the closure check must bind the lent workspace instead.
