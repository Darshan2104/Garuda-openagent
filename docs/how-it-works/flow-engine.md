# How a flow runs, step by step

A flow runs its steps in order in one workspace, writes down each step attempt before it launches and after it settles, and never runs a launched attempt a second time on its own.

```mermaid
flowchart TD
    yaml["garuda.yaml<br/>loaded and checked"] -->|valid| start["Flow session<br/>and workspace lease"]
    start -->|first step| intent["Write intent<br/>to the journal"]
    intent -->|then launch| step["Step session<br/>runs as its role"]
    step -->|settles| checks["Garuda's checks<br/>and outputs"]
    checks -->|always| receipt["Write-once receipt"]
    receipt -->|done: next step| intent
    receipt -->|last step done| completed["Flow completed"]
    receipt -->|stopped| stop["Flow stopped<br/>with a code"]
    stop -->|garuda flow resume| intent
    click yaml "../../workflows/defining-flows/" "Defining flows"
    click start "../../workflows/run-watch-resume/" "Run, watch and resume flows"
    click step "../../workflows/roles/" "Roles"
    click checks "../handoff/" "How agents hand work to each other"
    click stop "../../workflows/recovery/" "Recovery after a stop"
```

## In one paragraph

Garuda reads the flow from `garuda.yaml` and refuses a broken definition before anything runs. It then takes the workspace for the whole flow and runs the steps one at a time, each as its own session on the harness its role names. Before a step launches, Garuda writes an intent line; after it settles, Garuda checks the result itself and writes a receipt that is never changed. A step that failed stops the flow with a code, and `garuda flow resume` continues after the last finished step. A step that was launched but never settled is never run again automatically, because it may have half-edited your files.

**In brief**

- `garuda.yaml` is parsed and checked before anything runs: unknown keys, missing inputs and impossible reviews are refused at load time.
- One flow session holds the workspace lease from the first step to the last; each step borrows it and gives it back.
- Every step attempt is an **intent** line in an append-only journal, then a write-once **receipt** file. Both are fsynced.
- A step that has an intent but no receipt (its worker died) is **quarantined**, never replayed.
- `garuda flow resume` skips steps that already have a `done` receipt and continues with the next one.

The engine lives in `garuda/flows/engine.py` (the `FlowRunner` class). The CLI, the dashboard and the SDK reach it through `garuda/flows/service.py` (a [trigger](../features/triggers.md) starts a flow through the CLI's own path), and each step session is started by `garuda/flows/launch.py`.

## 1. Loading the flow definition

A flow is a list of steps under `flows.<name>.steps` in `garuda.yaml`. Garuda reads two optional files: the user file (normally `~/.agent/garuda.yaml`) and the project file `garuda.yaml` at the repository root. They are layered by `garuda/config/garuda_yaml.py`: package defaults, then the user file, then the trusted project file, then the CLI request. A named flow in a later layer replaces the whole definition below it. Values in the project file that need trust (commands, models, prompts) are withheld until those exact bytes are trusted.

Eleven flows ship with Garuda in `garuda/flows/packaged.py`: `plan-only`, `pair`, `plan-build-review`, `research`, `scout-plan-build-review`, `reviewed-plan`, `dual-review`, `team-build`, `gated-build`, `split-build-review` and `orchestrate`. `gated-build` has a sign-off step, so it runs only with `approvals.signoff_steps: true` in your user `garuda.yaml`; while that is off, `garuda flow run gated-build` refuses before any session starts (`flow.signoff_disabled`), and the flow's presence never makes your own file invalid. `split-build-review` has a delegate step with `mode: edit` and works the same way with `approvals.parallel_edits: true` (`flow.parallel_edits_disabled`). `orchestrate` has an `orchestrate` step and needs `flows.orchestrate: true` in your user-level `settings.yaml` (`flow.orchestrate_disabled`). A flow of the same name in your `garuda.yaml` replaces the packaged one. This is the packaged `plan-build-review`:

```yaml
plan-build-review:
  description: A plan, an implementation, and an independent review of it.
  steps:
    - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
    - {id: build, role: coder, inputs: [plan], outputs: [patch],
       review: {by: reviewer, max_rounds: 2}}
    - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
```

Parsing is strict. A step has exactly one of `role`, `parallel`, `delegate`, `orchestrate`, `signoff` or `check`. A flow has at most 32 steps, a parallel group at most 16 members, a delegate step at most 16 tasks a round, 5 rounds and 30 worker sessions, an orchestrate step at most 6 tasks a round, 5 rounds, 16 agents and 30 sessions, and `retries` is at most 10. A step without an `id` gets one: `ROLE-N` for a role step, `group-N` for a parallel group, and the kind's own name for the others (`delegate-N`, `orchestrate-N`, `signoff-N`, `check-N`). Four checks then run over the whole step list:

- **Inputs** (`validate_flow_inputs`): every input must be an output of an earlier step. An input no earlier step can produce is a load error, not a mid-run failure.
- **Reviews** (`validate_flow_reviews`): a reviewed step must name the role of the flow's last step as its reviewer, and that last step must output a `review`.
- **Retries** (`validate_flow_retries`): `retries` applies to plain steps only. A parallel group, a reviewed step and the terminal reviewer of a reviewed flow cannot carry it.
- **Branches** (`validate_flow_branches`, #1054): every `on_result` result and target is known, every loop passes through a step with `max_hops`, every step is reachable, and the end is reachable along `done` results. A no-op for a flow without `on_result`.

`garuda flow list` shows every flow available in a project and where it came from; `garuda config show --flow plan-build-review` prints one to copy.

## 2. Starting the run

`garuda flow run plan-build-review -t "<task>"` goes through `FlowExecutionService` in `garuda/flows/service.py`. It resolves the effective configuration, finds the flow, and refuses with `flow.missing_roles` if the flow names a role you have not defined. It also picks the isolation mode: your checkout (`shared`, the default) or a fresh Git worktree from `HEAD` (`worktree`, from `--isolation` or the flow's `isolation` key). Then it builds a `FlowRunner` and calls `run()`.

`run()` does these things before the first step:

1. **Takes the workspace lease.** `WorkspaceLeaseGuard` (`garuda/interfaces/run_guard.py`) takes the lease once for the whole flow. Its mode is `read-only` when every step is `no-edits`, otherwise `mutating`. A heartbeat keeps it alive while the flow runs.
2. **Creates the flow session.** The flow is itself a session, stored like any other under the sessions root (`~/.agent/sessions/` by default). Its `meta.json` gets `kind: flow`, the step ids and `flow_state: running`. The flow's own records go into a `flow/` directory inside it.
3. **Checks what can be checked up front.** Confinement images for read-only external steps (a step whose harness opted in to the separated tier, `readonly_without_docker: copy`, with no image needs none), and whether every review can be independent. A flow whose review could never be independent stops here, before any step launches.

The flow directory ends up looking like this:

```text
<sessions root>/<flow session>/flow/
  journal.jsonl            append-only: one intent and one receipt line per attempt
  receipts/<step>-<n>.json write-once receipt for attempt n of a step
  artifacts/<step>-<n>-<type>.txt  typed outputs (plan, patch, review, ...)
  launches/<step>-<n>.json which step session an in-flight attempt runs as
  progress/, snapshots/    long-step progress and parallel-group snapshots
  checkpoints.jsonl        worktree flows only
```

## 3. One step attempt

Each step runs in `_run_step`. The order matters, so here it is in full.

```mermaid
sequenceDiagram
    participant E as Engine
    participant J as journal.jsonl
    participant L as Launcher
    participant S as Step session
    participant R as receipts/
    E->>E: resolve and check inputs
    E->>E: assemble the prompt
    E->>J: append intent (fsync)
    E->>L: launch with a lease capability
    L->>S: run as the step's role
    S-->>L: final output
    L-->>E: StepResult
    E->>E: revoke capability, no-edits check
    E->>E: extract outputs, store artifacts
    E->>R: write receipt once (fsync)
    E->>J: append receipt line (fsync)
```

1. **Inputs.** Each declared input is resolved from earlier receipts and loaded from the flow directory. The loader checks the file's digest, size and location, and refuses one produced against a different workspace version where that matters. See [How agents hand work to each other](handoff.md) for the details.
2. **Prompt.** `garuda/flows/prompting.py` assembles the task, a `[garuda]` line naming the step and role, the step's own `prompt` if it has one, the fenced inputs and the output instructions.
3. **Intent.** One JSON line is appended to `journal.jsonl` and fsynced *before* anything launches:

    ```json
    {"at": "2026-12-07T10:15:02+00:00", "attempt": 1, "event": "intent", "index": 1, "step": "build"}
    ```

4. **Launch.** The engine asks the lease for a capability scoped to this one attempt (`lease.delegate`) and hands it to the launcher. `launch_step` in `garuda/flows/launch.py` runs a native step through the native agent loop and an external one over ACP. Either way the step is its own session with its own baseline and delta. When the attempt ends, the capability is revoked, so no step can keep the workspace.
5. **Checks after the run.** A `no-edits` step is compared before and after with `NoEditsGuard`; any change stops the flow with `flow.no_edits_changed`, naming the changed paths. A resume refuses, launching nothing, while that recorded change is still in the workspace, and never reverts it (#1217). A step in the separated tier (#1137) ran against a throwaway copy under `flow/snapshots/<step>-<n>` instead of the workspace: the workspace is compared whatever its write policy, a change to the copy also stops it with `flow.no_edits_changed`, and the copy is deleted (`copy_check`, `copy_removed` and `readonly_tier: separated` in the receipt). The workspace version is recorded again.
6. **Outputs.** Declared outputs are read only from the structured `<garuda-artifact>` blocks at the end of the step's final output. Each one is redacted, bounded and stored once. A missing block stops the flow with `flow.output_missing`.
7. **Refusal.** For a step on an external harness, the engine reads the stop reason of the harness's last turn (`FlowRunner._refused_turn`). A turn that ended `refusal` is never the step's work, even when the reply holds every output block: the attempt is recorded `stopped` with `flow.step_refused`, its outputs are dropped, and it is never recorded `done` or retried.
8. **Receipt.** The receipt is written with exclusive create and owner-read-only mode (`0400`), then a `receipt` line is appended to the journal.

A receipt records what the attempt was, what it read and what it produced. Trimmed, it looks like this:

```json
{
 "attempt": 1,
 "index": 1,
 "inputs": [{"type": "plan", "producer_step": "plan", "digest": "…", "path": "artifacts/plan-1-plan.txt", "…": "…"}],
 "outputs": [{"type": "patch", "producer_step": "build", "digest": "…", "path": "artifacts/build-1-patch.txt", "…": "…"}],
 "role": "coder",
 "session_id": "…",
 "status": "done",
 "step": "build",
 "success": true,
 "workspace_version_before": "…",
 "workspace_version_after": "…",
 "started_at": "…", "finished_at": "…", "duration_ms": 412345,
 "measure": {"…": "…"}
}
```

The workspace version is a short fingerprint of the Git state (`fingerprint` in `garuda/core/acceptance.py`). A stopped attempt gets `status: stopped` and a `stop` record with its code, message and, for a failed step, its cause. The `measure` block (`garuda/flows/measure.py`) records the prompt's size by part, turns, tool calls and the harness's own usage reports; it is read from what was already saved and never fails the step.

With `flows.protections: true` in the user-level `settings.yaml` (`garuda/flows/protections.py`), a `done` receipt of a step that outputs a `patch` also carries `change`: Garuda's own measure of whether the step changed the workspace since its first attempt's baseline (`changed`, `unchanged` or `unknown`, from `garuda/flows/patch_change.py`; git-ignored files are not measured). A later step that reads that `patch` is told in a `[garuda]` line when Garuda measured no change, so an empty change is never passed on as if it were work. The switch is user level only, off by default, and a flow keeps the value it started with: a resume never reads the live setting.

## 4. Parallel groups

A step with `parallel: [role-a, role-b]` is a review group (`_run_group`). The engine copies the workspace into a detached snapshot repository under `flow/snapshots/<step>-<n>`, and every member reviews that snapshot, not your workspace. External members must be `readonly` roles, and their Docker confinement is checked before any member launches. A member whose harness opted in to the separated tier (no image, `readonly_without_docker: copy`) skips that proof and runs on the host against the same snapshot (`StepLaunch.separated`), which is deleted after the group; it is labelled `separated`, never confined. All members then launch at once with the same prompt.

Afterwards both the source workspace and the snapshot must be unchanged, or the flow stops with `flow.parallel_changed`. Each member's outputs are stored under its own name (`<step>-<role>`), and the group writes one receipt with a `members` list. When members wrote requirements ledgers, the receipt also holds the [combined requirements table](../workflows/defining-flows.md#combined-requirements) Garuda built from them (rows keyed by the ids of the plan the group reads, or by each member's own ids, said so, when there is none; each member's status and the strictest one; bound to the artifacts' digests), and `requirements_gate: true` on a group that reads a plan stops the flow on an unmet plan requirement (`flow.requirements_unmet`). A dashboard-owned or checked flow refuses parallel groups (`flow.parallel_verification_unavailable`), because members run in-process, outside the owned worker supervision those flows need, unless `approvals.owned_shapes` admitted the run (recorded as `flow_owned_shapes` in the flow's meta, which a resume reads). Then `garuda/flows/owned_group.py` runs the attempt instead: no snapshot; each member is an owned worker (launch id `<step>:<role>`, its own capability `lease.delegate("<flow>:<step>:<role>:<attempt>")`, `no_edits`, no approval handler) launched concurrently in the workspace under the flow's exclusive lease, with the source guard taken before the first launch. Each member's closure is verified as soon as its launch returns (`_closed_step(..., member=True)`: bound to the member's launch id, flow, attempt, parent owner and, for a dashboard flow, the operation's workspace; an ACP member also proves its containers absent), then the source check, then the attempt's one evidence boundary. The receipt (`owned: true`) adds `closures`, one per launched member, which `_evidence_coverage` verifies with `_group_closures` for any `parallel` step. An unproved member stops the heartbeat and quarantines the flow (`flow.cleanup_unproved`) with the intent unsettled; a capacity refusal waits like a delegate session; a signal settles `flow.interrupted` once every member is proved closed, and a resume runs the whole group again. `crash.prove` refuses a group attempt (it has one launch record per member, `<step>:<role>-<n>.json`).

## 5. Delegate steps

A step with `delegate: {lead, worker, citer, max_workers, max_rounds}` (`citer` optional) runs in `run_delegate` (`garuda/flows/delegate.py`). Before any session it refuses an owned flow (checked or dashboard-started) the engine did not admit (`approvals.owned_delegate`; see the end of this section) (`flow.delegate_verification_unavailable`), a lead, worker or citer that is not a `claude` role with `permissions: smart` (`flow.delegate_role_unsupported`) and a workspace whose manifest cannot be taken (`flow.workspace_uncheckable`). It then writes one journal intent for the attempt and loops:

1. A **lead turn** is a fresh session. Its prompt (`prompting.assemble_lead`) re-sends what Garuda recorded: the lead's latest plan, the tasks issued, every finished worker's notes and the failed tasks. Its reply must end with a `tasks` block (required on turn 1) or a `summary` block (required on the last turn, `max_rounds + 1`). An unusable reply gets one more session for the turn, then stops the step (`flow.tasks_invalid` or `flow.output_missing`).
2. A `tasks` block (strict JSON, validated by `validate_tasks`) starts a **round**: one worker session per task, at most `min(max_workers, harnesses.<id>.max_parallel)` at once, each with its own one-turn repair for a missing or malformed `notes` block. A failed worker is recorded with Garuda's reason and reported to the lead; a round in which every worker failed stops the step.
3. With a `citer`, the accepted summary gets a **citation pass** (`_Delegate.cite`): one session, launched like a lead session, whose prompt (`prompting.assemble_citer`) fences the summary and every worker's notes. Its `summary` becomes the step's `summary` output; the lead's uncited summary stays stored and is named in the receipt's `citation` block. An unusable reply gets one repair session, then stops the step (`flow.output_missing`, or the artifact code).

Every session launches with `no_edits=False` and no lease capability, in its own empty scratch directory under `<flow dir>/delegate/<step>-<attempt>/`, in Claude's `default` mode, without the role's `approvals.allow`. The lead's and the citer's permission requests are all denied; a worker's `fetch` requests for a search or a public `http`/`https` URL are approved (`garuda/acp/fetch_policy.py`) and recorded. Afterwards the workspace must be unchanged (`flow.no_edits_changed`) and every scratch directory empty. This is a guardrail, not confinement; its limits are listed in [Research flows](../workflows/research-flows.md#the-guardrail).

Each settled lead turn, worker and citation pass is appended to a progress file, `progress/<step>-<attempt>.delegate.jsonl`, after a `start` record holding a digest of the attempt's context (settings, step prompt, roles, task, inputs). The attempt ends with one receipt with `kind: delegate`, its `rounds`, its `final` lead turn, its `citation` block (with a citer) and a `members` list (every lead turn as `lead-<k>`, every worker as `r<k>-<id>`, the citer as `citer` and `citer-repair`), so a later step's plain `notes` input receives every worker's notes. On resume, a new attempt reuses the latest earlier attempt's settled lead turns and workers when its context digest (which leaves the citer out) is the same and its workspace check passed; it reuses a settled citation pass only when the citer role and the digests of the summary and notes it was given are the same.

In a checked flow or a dashboard-started flow admitted by `FlowRunner._owned_delegate_gate` (`garuda flow run` with `--check`, or a dashboard flow start or owned resume, with `approvals.owned_delegate: true`, #1172), every session is instead an owned worker (`garuda/runtime/owned_role.py`) under the Linux subreaper, in the same scratch directory, borrowing the flow's lease through its own capability `<flow>:<step>:<label>:<attempt>`. The forced mode, the denials and the worker's approved `fetch` kind travel in the owned request; the worker refuses any session directory outside the flow's private directory. Each session's bound closure is verified before its reply is read and listed in the receipt's `closures`; it names the lent workspace (for a dashboard flow, the operation's admitted workspace), the session's scratch directory (`session_workspace_identity`) and, for a dashboard flow, the operation (`operation_id`), and a closure naming any other is refused as unproved; the attempt keeps its one intent and one receipt and gets one `evidence_boundary` after every session closed. An unproved closure quarantines the flow (`flow.cleanup_unproved`). A SIGTERM or Ctrl-C (or the dashboard stopping) whose sessions all closed provably settles the attempt as `flow.interrupted`, which `flow resume` (or the dashboard's owned resume) continues with the reuse above; a crashed attempt is never continued (`garuda/flows/crash.py`). The design is [owned delegate steps](../design/2026-12-13-owned-delegate-steps-design.md).

In a checked CLI flow or a dashboard-started flow, an admitted delegate step with `mode: edit` (`garuda/flows/delegate_edit.py`, also behind `approvals.parallel_edits`) runs the same way: each lead, worker and repair session is an owned worker in its own copy (`<flow>/copies/<random>/work`), which `execute_owned_role` accepts only when the attempt's progress file records it for that session; its closure binds that copy as `session_workspace_identity`. Every closure is verified before the session's reply is read or its copy captured. The combine stays the parent's own work under the flow's lease (one writer), proved and applied once; the attempt's one evidence boundary is taken after the apply, so the flow's checks and the boundary's segment both cover the combined change. A provably closed interrupt while the sessions run settles as `flow.interrupted` with nothing applied (`combine.status: not_applied`); a resume reuses the settled lead turns and the done workers whose stored patches prove again. A cancellation after the sessions settled (the workspace check, the proof, the apply) leaves the intent without a receipt, which is never replayed, and `flow.delegate_combine_recorded` refuses any later attempt after `applying`. Review rounds (`review: {by, max_rounds}`) run `run_edit` again as owned sessions, and the reviewer, an ordinary owned step, stays bound to the combined candidate (`packet_digest`, `flow.review_stale_candidate`). A dashboard flow (#1172 part 4) runs in the shared checkout only; its sessions' closures also name the operation, the parent requires each closure's copy to be the one the progress file last recorded for that session (`_EditDelegate._session_directory`), and the operation's admitted workspace identity is checked last before `combine: applying` (`flow.workspace_changed`, recorded as a refused combine, nothing applied).

### Orchestrate steps

A step with `orchestrate: {lead, agents, max_rounds, max_parallel}` runs in `garuda/flows/orchestrate.py`. It needs `flows.orchestrate: true` in the user-level `settings.yaml`. Unlike in a plain delegate step, the agents can edit, and each agent has its own role, so it can run on any harness.

1. Garuda captures the Git workspace once and makes an integration copy of it.
2. Each **lead turn** is a fresh session in a throwaway copy of that integration copy. It ends with a `tasks` block or a `summary` block. An unusable reply gets one fresh retry.
3. A `tasks` block starts a **round**. Every task runs as its own session in its own copy, at most `min(max_parallel, harnesses.<id>.max_parallel)` at once per harness. A task that changed a file outside its `paths`, or gave no notes after one repair turn, fails and none of its changes are kept.
4. Garuda proves the accepted patches of a round and applies them to the integration copy, so the next round starts from them.
5. On the summary, Garuda applies the whole change to your workspace once. If the workspace changed in the meantime, nothing is applied (`combine.stale_base`).

The defaults are 3 rounds and 3 tasks at once. Two rounds in a row in which every task failed stop the step with `flow.orchestrate_stalled`. Lead turns, tasks and accepted patches are written to an append-only progress file, so a resume reuses the work that still proves valid. In a checked flow or a dashboard-started flow every session is an owned worker, as in an admitted delegate step (`garuda/flows/orchestrate_owned.py`). How to write one, and where it does not run, is in [Dynamic workflows](../workflows/orchestrate.md).

## 6. Retries

A plain step with `retries: N` may run again after a retryable stop. Only these stops count (`RETRYABLE_STOPS` in `garuda/flows/engine.py`): `flow.step_failed`, `flow.output_missing`, `flow.artifact_too_large`, `flow.artifact_malformed` and `flow.step_cut_off`. Refusals, no-edits violations, interruptions, liveness stops and quota waits are never retried. An attempt that never launched (an input error, for example) is not retried either. An attempt that stopped with `flow.infra_wait` (section 8) does not count against the budget.

Attempt numbers come from the receipts on disk, so a retry gets the next free number and its own receipt. The retry's prompt ends with a note:

```text
[garuda] An earlier attempt of this step failed. Its partial edits may already be in the workspace; inspect existing work before acting.
```

With `flows.protections` on, the retry of a plain step (one without `long_run`) is also told why the last attempt failed (`attempt_facts` in `garuda/flows/memory.py`). The facts come from that attempt's receipt only: its stop code, the declared outputs that were missing, the recorded cause and the harness's stop reason. Text Garuda did not write (the error message, and for a step that may edit, the names of the files it changed) is fenced as data. The note is at most 1,500 characters. The first attempt after a `garuda flow resume` gets the same facts. The switch also gives a failed read-only plain step one automatic retry (`default_retries`); a step that may edit is never retried automatically.

`retries` is refused for run parents and quota-recovered flows (`flow.retries_unsupported`), and for checked flows unless `approvals.owned_shapes` is on. With it on, each attempt of a checked flow is its own owned worker with its own receipt and evidence boundary, and the final evidence covers every attempt.

### Branching (`on_result`)

With `flows.branching` on in the user-level `settings.yaml`, a flow whose steps use `on_result` runs from `FlowRunner._run_branching` instead of the list-order loop; every other flow keeps the loop unchanged. One step is visited at a time. A plain step runs through `_run_with_retries`, a reviewed step through its whole review loop, so every visit is a new attempt with its own intent and receipt. Its result is `done`, or a retryable stop code from an attempt that launched and settled; that result's route, else the next main-line step (list order, skipping branch steps and the terminal reviewer), is where the flow goes. A route taken past the step's `max_hops` stops with `flow.max_hops_reached`. The cursor, hop counts and path are published as the flow-session meta `flow_branch` after each decision and before the next intent. On resume, an attempt that already settled for the cursor is decided again instead of run again, and a missing or mismatched record stops with `flow.branch_state_invalid`. At load, a step's inputs must come from a step that finished `done` on every path to it, so a branch step that may never run is never a reader's only producer. Quota-recovered runs refuse a branching flow (`flow.branching_unsupported`), and so do checked and dashboard-owned runs unless `approvals.owned_shapes` admitted the run (`flow_owned_shapes`) and the flow has no check step (a check step's command runs outside any owned worker, with no closure or evidence boundary). An admitted run takes the same `_run_branching` path: every visit is an owned attempt; a routed failure's settled receipt goes into `_walked_past`, as a retried attempt's does, so the final coverage check still sees every attempt; the checks run once after `_run_branching` returns. `flow.max_hops_reached` is not a resumable checked stop, so it keeps no checkpoint. With the branching setting off it is refused before the run starts (`flow.branching_disabled`).

A check step (#1138, also behind `flows.check_steps`) makes a flow a branching flow. `_run_branching` hands it to `FlowRunner._run_check_step`, which journals an intent, runs the command through `garuda.flows.check_step` in the flow's workspace (its own process group, output to a temporary file, SIGTERM then SIGKILL on timeout, SIGKILL at once on cancellation; the output is redacted before its tail is cut) and writes one receipt with `kind: check` and no session. An attempt that reached an exit status settles `done` with `check.result` (`check.passed` or `check.failed`), which is what the branch decision reads, never the status; its declared `findings` are Garuda's redacted record. A timeout or a command that could not start settles `stopped` (`flow.check_timeout`, `flow.check_unavailable`) and never routes, and an unrouted `check.failed` stops with `flow.check_failed`; a resume runs the check again.

## 7. Review loops

A step with `review: {by: reviewer, max_rounds: N}` runs in `_review_loop` together with the flow's last step. The reviewed step runs, then the reviewer gets a frozen review packet of the candidate. If the reviewer asks for changes, only the reviewed step runs again, with the findings, and then the reviewer. `max_rounds: 2` means at most three coder/reviewer pairs. The flow ends approved or stops with `flow.review_changes_requested`. How the packet, findings and round briefs are built is in [How agents hand work to each other](handoff.md); how an approval is bound to the exact candidate is in [How checked flows prove the result](checked-flows.md).

## 8. Stops

Anything that ends the flow early raises `FlowStopped`, which carries a stable code such as `flow.step_failed`, `flow.input_stale` or `flow.no_edits_changed`. The engine then publishes the flow session's state:

| `flow_state` | When |
| --- | --- |
| `completed` | every step settled `done` |
| `stopped` | a step stopped with a code; `flow_stop` records the code, step and message (`flow.interrupted` is shown as interrupted) |
| `interrupted` | the process was cancelled or crashed mid-flow |
| `quarantined` | a launched attempt has no receipt or was interrupted without proof, or cleanup or evidence could not be proved |

Two kinds of stop come from the step's own limits. With `limits` set, a step that runs past `deadline_min` stops with `flow.step_deadline`, and one whose harness sends nothing for `silence_min` stops with `flow.step_silent`. While a tool call is running, `tool_silence_min` applies instead; if you set only `silence_min`, it defaults to the larger of that and 120 minutes. With `flows.protections` on, an external-harness step with no silence limit of its own gets 30 minutes of silence and 120 minutes while a tool call runs (`default_limits` in `garuda/flows/protections.py`); `deadline_min` is never defaulted. A Claude usage limit stops the step with `flow.quota_wait` instead of `flow.step_failed`; see [How quota recovery works](quota-recovery.md).

Some stops are waits, not failures:

- **Infrastructure failures** (`garuda/flows/infra_wait.py`). With `infra_wait: true` on the flow, or by default with `flows.protections` on, a step whose harness exited mid-turn, or whose error names an overload, a 5xx status or a dropped connection, stops with the resumable `flow.infra_wait` instead of `flow.step_failed`. The `garuda flow run` or `garuda flow resume` process (or the SDK) that settled the stop waits 30, 120, 300, 600 and then 900 seconds between tries, at most 3,600 seconds in all for one step, and then continues the flow as a resume does. Past that cap the stop stays `flow.infra_wait` and nothing waits; `garuda flow resume` runs the step again. A dashboard-owned flow does not wait in place.
- **Sign-off steps** (`garuda/flows/signoff.py`, behind `approvals.signoff_steps`). A `signoff` step launches no agent. It shows the artifact of the step before it and stops the flow with the resumable `flow.signoff_wait` until a person answers with `garuda flow signoff`. An approval lets `garuda flow resume` continue; a rejection with a note runs the producing step again, up to `max_rounds` times, and otherwise stops the flow with `flow.signoff_rejected`. Its records live in `flow/signoffs/`, not in receipts or the journal.

Two things run beside the engine and never change a flow's result. With a `notify` entry in the user-level `settings.yaml`, `garuda/flows/notify.py` tells a person once when a flow finishes, stops, is quarantined or waits. With `flows.keep_awake: true`, `garuda/runtime/keep_awake.py` holds a sleep inhibitor (`caffeinate` on macOS, `systemd-inhibit` on Linux) while a flow or a wait is active; it is best effort, never a guarantee.

A flow run without `--check` (from the CLI or the SDK) enters a run lineage scope (`garuda/runtime/lineage_scope.py`) that mints one token for the run; `child_environment` in `garuda/acp/client.py` adds it to every ACP harness's `GARUDA_OWNER_LINEAGE`, and descendants inherit it. When Ctrl-C or SIGTERM cancels a step, every launcher's cleanup runs first, then `FlowRunner._settle_interruption` asks `garuda/flows/interruption.py` for a proof: `token_scan` in `garuda/runtime/ownership.py` looks for a live process carrying the token (`/proc` on Linux, one `ps -E` snapshot on macOS), re-scanning for up to two seconds. A clean scan gives the attempt a `stopped` receipt with `flow.interrupted` and the proof under `interruption`, so resume runs it again. Survivors, an inconclusive scan, a Docker launch or a native step give a `quarantined` receipt whose reason says what is uncertain, and the flow stops `flow.quarantined`. Nothing is signalled by the proof. A descendant that cleared its whole environment does not carry the token, and neither does work handed to another long-lived service (a process started through an already running tmux server, the Docker daemon, systemd or launchd is that service's child), so the scan cannot see either; a checked flow's Linux subreaper proves more for the first. A delegate edit or orchestrate attempt whose progress reached `combine: applying` is never proved (`interruption.attempt_proof`), since Garuda's own process writes the combination. A quarantined interruption receipt gets no worktree checkpoint, and `garuda sessions merge` refuses the quarantined flow. The scope is skipped for a run with scheduled quota recovery, which keeps the older rule below.

## 9. Resume

`garuda flow resume <flow-session>` runs the same `FlowRunner.run()` with `resume=True`. Before it decides anything, it makes sure the flow is not still running:

1. It tries to take the lease. If another process holds it, and that holder is this flow's own live process (same pid and start identity), it refuses with `flow.resume_in_progress` and writes nothing.
2. `recover()` reads the journal. For every intent with no receipt it writes a `quarantined` receipt: the worker stopped after the step launched, so the step may have half-edited files.
3. If any attempt is quarantined, the resume stops with `flow.quarantined`. For a flow run without `--check`, a launched attempt the interruption did not settle (a SIGKILL, a crash) has no proof its process tree is gone, so it tells you to inspect the workspace and start a new flow. An attempt settled as `flow.interrupted` has a receipt and is not quarantined.
4. Otherwise every step with a `done` receipt is skipped, and the flow continues with the first step that has none. A reviewed step with a receipt but no recorded approval of that exact candidate stops with `flow.review_unresolved`.

A step's `retries` budget counts all its attempts, including those before the resume: a resume after the retries ran out runs the step once more and never retries it again. A checked flow resumes from its saved checkpoint instead, and can settle a crashed attempt once its whole process tree is proved gone; see [How checked flows prove the result](checked-flows.md).

A flow run in its own worktree also gets a checkpoint after every attempt: a commit of the worktree's full state, published on a private ref `refs/garuda/<flow session>/<n>` (`garuda/flows/checkpoints.py`). Your branch, index and `HEAD` are never touched. `garuda flow rollback <flow-session> --to N` restores a stopped worktree flow's files to one of them.

## Why it works this way

- **Intent before launch.** A step that starts editing files and then dies leaves a journal line behind. Without it, a crash would look like a step that never ran, and a resume would run it again on top of its own half-finished edits.
- **Never replay a launched attempt.** An agent's run is not repeatable and its edits are not transactional. Replaying it automatically could apply a change twice or fight a process that is still alive. Garuda stops and asks a person to look instead.
- **Write-once, fsynced records.** Receipts are created exclusively and made read-only, and every journal append is fsynced, so a receipt on disk means the attempt really settled, and nothing later can quietly rewrite it.
- **One lease, borrowed per step.** Holding the lease for the whole flow stops another run from slipping into the workspace between steps; scoping and revoking each step's capability stops a step from holding it after it ends.
- **Strict loading.** Mistakes in the step list (an input nothing produces, a reviewer that is not the last step) are cheaper to find before an hour of agent work than after.

## Next steps

<div class="grid cards" markdown>

-   :material-swap-horizontal: **Next explainer: handoff**

    ---

    How one step's work reaches the next: artifacts, inputs, fences and review packets.

    [:octicons-arrow-right-24: How agents hand work to each other](handoff.md)

-   :material-file-cog-outline: **Define your own flow**

    ---

    Steps, inputs and outputs, review rounds, retries and protections in `garuda.yaml`.

    [:octicons-arrow-right-24: Defining flows](../workflows/defining-flows.md)

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    The commands that start a flow, show its receipts and continue it after a stop.

    [:octicons-arrow-right-24: Run, watch and resume flows](../workflows/run-watch-resume.md)

-   :material-lifebuoy: **Recover after a stop**

    ---

    What each stop means and what to do: interruptions, quarantine, usage limits and outages.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

</div>

Also: [Workflows](../workflows/index.md), [How checked flows prove the result](checked-flows.md), [How one step runs for hours](long-steps.md), [How Garuda drives another harness over ACP](acp.md) and [How quota recovery works](quota-recovery.md).
