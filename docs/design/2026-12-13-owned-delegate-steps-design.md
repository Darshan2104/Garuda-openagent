# Owned delegate steps (checked flows and dashboard starts)

**Status: parts 1, 2 and 3 implemented, 2026-12-13.** Design record for
[#1172](https://github.com/Darshan2104/Garuda-openagent/issues/1172). Part 1
runs a `delegate` step with `mode: research` in a checked CLI flow; part 2 runs
one with `mode: edit` (`split-build-review`) there too; part 3 starts and
resumes a research flow from the dashboard. A dashboard start of an editing
delegate step still keeps today's refusal (see "Later parts").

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

- **Edit mode from the dashboard.** A dashboard start or owned resume of a
  flow with a `mode: edit` delegate step still refuses before its lease, with
  the engine's code and the edit-mode message
  (`FlowRunner._owned_delegate_gate`, `flow_authority`). It would combine the
  part 2 sessions under the part 3 operation binding: each copy session's
  closure already binds its copy as `session_workspace_identity`, so what is
  left is admission, the authority envelope and the dashboard's view of the
  combine.

## Part 3: dashboard starts

**Admission.** `FlowRunner._owned_delegate_gate` also admits a dashboard flow
(`owned_flow`: an operation binding, not a run parent or a queued background
run), checked or not, start or owned resume, with the flag on and only
`mode: research`. A quota recovery continuation, a run parent and a queued
background run still refuse with today's code and message, and so does
everything with the flag off. The authority (`flow_authority`) admits the same
shape: with the flag on, a research delegate step's lead, worker and citer
roles are scoped against the dashboard ceiling like any role and listed in the
envelope's `steps` (`delegate: {part, mode}`), and the envelope carries
`flow.owned_delegate: true`, so the setting is part of the start's authority
digest. With the flag off the blocker (and every envelope) is byte-for-byte
today's; `mode: edit` is blocked with the engine's code and its own message.
The Flows page and a read-only dashboard read the same authority.

**Approvals.** The dashboard's approval broker is never attached to a delegate
session: as from a terminal, the lead's and citer's asks and a worker's asks
outside public fetches are denied and recorded. The guardrail, not a person,
decides; the dashboard ceiling still bounds each role's configured permission.

**Closure binding.** A scratch directory has no admitted identity, so an owned
delegate session's request and closure bind three things:

- `workspace_identity`: the workspace its capability lends (the flow's lease
  workspace; for a dashboard flow the operation's admitted workspace or its
  execution worktree), the same field a role step's closure carries. The
  launch passes the operation's identity, so preparation refuses
  `flow.workspace_changed` before any worker starts when the workspace was
  replaced; the worker re-checks it before activation.
- `session_workspace_identity`: the session's scratch directory, checked by
  the worker before activation and by the parent against the scratch it made.
  It must differ from the lent workspace's.
- `operation_id`: the dashboard operation (start or owned resume) the session
  ran under; absent for a CLI flow.

The parent (`FlowRunner._closed_step` with `_delegate_binding`) refuses a
closure whose `workspace_identity` is not the operation's (for a CLI flow, the
flow workspace's current identity), whose scratch identity is missing,
malformed, equal to the workspace's or not the scratch it made, or whose
`operation_id` is another operation's or missing. As for any unproved closure,
the heartbeat stops, the lease stays quarantined and the flow is quarantined
(`flow.cleanup_unproved`) with the intent unsettled; the start operation stays
quarantined and no resume is admitted. The receipt's `closures` keep both new
fields, so evidence coverage re-verifies them for a checked dashboard flow.
`parent_owner` (the lease epoch) already separates a start from the resume
that superseded it; `operation_id` names the operation directly.

**Stop, resume and crash.** Stopping the dashboard cancels the operation:
when every launched session's closure is proved, the attempt settles as
`flow.interrupted` (for a flow without checks too, as for a dashboard role
step), and its message names the dashboard's Resume. The owned resume runs a
new attempt that reuses the settled lead turns and workers; its sessions name
the resume operation. If the flag was turned off since, the recompiled start no
longer matches and the resume refuses before its lease. A dashboard that died
mid-attempt is never continued: the owned resume's crash proof refuses a
delegate attempt (part 1's `crash.prove` refusal), read-only, before any
operation is recorded.

**What the dashboard shows.** Each owned session records `flow_step` with its
launch id (`research:lead-1`, `research:r1-eu`), so while it runs the Overview
nests it under its flow and the Sessions list names its step; the session page
draws the attempt's rounds, workers and lead sessions from the receipt as for
a terminal run.

## Part 4: dashboard starts of edit mode

**Admission.** With `approvals.owned_delegate: true` and
`approvals.parallel_edits: true`, `FlowRunner._owned_delegate_gate` admits a
dashboard flow start or owned resume of a `mode: edit` step too, checked or not.
`flow_authority` (`authority._delegate_scope`) admits the same shape: the lead
and worker roles are scoped against the dashboard ceiling (`no_edits: false`,
`delegate: {part, mode: "edit"}`), the step's `review.by` reviewer is scoped as
any reviewed step's, and the envelope carries `flow.owned_delegate: true` and
`flow.parallel_edits: true`, so turning either off after a preview changes the
authority digest and the start or resume refuses. `approvals.parallel_edits`
stays required exactly as from a terminal: loading the configuration refuses the
flow (`config.parallel_edits_disabled`), the authority refuses on its own with
`flow.parallel_edits_disabled`, and so does the engine's gate. With
`approvals.owned_delegate` off every refusal is part 3's, byte for byte. A
quota recovery continuation, a run parent and a queued background run still
refuse. The dashboard preview's readiness checks the reviewer's independence
against the lead and the worker, as the engine does (it used to fail on a
reviewed step without a `role`).

**Isolation.** A dashboard flow always runs in the shared checkout (a
non-shared `isolation` is refused before admission, and the flow service passes
`shared`), so the combine applies into the operation's admitted workspace.
Before `combine: applying` the parent re-checks the admitted identity
(`FlowRunner._validate_operation_workspace`): a workspace replaced at the same
path since admission, even with the same content, stops the step with
`flow.workspace_changed`, recorded as a refused combine, with nothing applied.
The stale-base check compares content only, so it alone would not catch this.

**Closure binding.** An edit session's directory is its copy
`<flow>/copies/<32 hex>/work`. Its closure binds the lent workspace
(`workspace_identity`, the operation's), the operation (`operation_id`) and
`session_workspace_identity`, which the parent requires to be the identity of
the copy the attempt's progress file last recorded for that session's label
(`_EditDelegate._session_directory`), and that copy must be the directory the
session ran in. Another session's copy, another attempt's copy, the workspace
itself, another operation or none quarantines the flow
(`flow.cleanup_unproved`) with nothing applied, the intent unsettled and no
resume admitted.

**Stop, resume and crash.** A stop of the dashboard while sessions run, with
every launched session's closure proved, settles the attempt as
`flow.interrupted` with `combine: not_applied`; its message names the
dashboard's Resume (and "under the original checks" only for a checked flow).
The owned resume runs a new attempt that reuses the settled lead turns and the
done workers whose stored patches prove again; its sessions name the resume
operation. A stop during the combine (after `combine: applying`) leaves the
intent without a receipt: never replayed, and the owned resume refuses. A
crashed dashboard's attempt is never continued (`crash.prove`).

**Journal and evidence.** Exactly two journal entries per attempt (intent and
receipt). With checks, the attempt's one evidence boundary is taken after the
combine, so the flow's checks and the reviewer's packet see the combined
change; the reviewer keeps `packet_digest` binding, independence and the
stale-candidate refusal.

**Approvals and UI.** No approval broker is attached to a delegate session:
asks outside a role's `approvals.allow` are denied, as from a terminal. Each
session records `flow_step` (`build:lead-1`, `build:r1-api`), so the Overview
nests it under its flow. The session page's delegate attempt shows its mode
and its combine: applied (files changed), refused (Garuda's code and message)
or not applied (why).

**Not covered.** A running worker can still write into a sibling's copy or the
progress file (separation, not confinement); locking each copy to its own
session is [#1183](https://github.com/Darshan2104/Garuda-openagent/issues/1183).
