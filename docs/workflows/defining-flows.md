# Defining a flow

Write your own flow in `garuda.yaml`: the steps, what each one reads and writes, who reviews whom, and what happens when a step fails.

A **flow** is a named list of steps under `flows:` in `garuda.yaml`. Each step
is run by a role (or a parallel group of roles, or a lead role and its
workers) as its own session, takes typed artifacts from earlier steps and
produces its own. Steps run in order,
in one workspace that nothing else can edit while the flow runs.

Write your own flow when the [packaged flows](starters.md#packaged-flows) do not fit: you want a different sequence, extra
reviewers, a step's own instructions, retries, limits or a worktree. New to
flows? [Build your own workflow](build-your-own.md) builds one step by step;
this page is the complete reference. To get a first version from a plain
description, see [Create a flow from a description](describe-a-flow.md).

## At a glance

The smallest useful flow: a coder builds, an independent reviewer reviews, and
the coder gets at most two more rounds to fix what the reviewer finds.

```yaml title="garuda.yaml"
flows:
  build-and-review:
    description: Build, then an independent review.
    steps:
      - {id: build, role: coder, outputs: [patch], review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

```bash
garuda config check
garuda flow list
garuda flow run build-and-review -t "Make the retry delay configurable"
```

`garuda config check` validates the file without starting anything, and
`garuda flow list` shows the flow with the roles it needs.

```mermaid
flowchart LR
  build["build<br/>role: coder"] -- "patch" --> review["review<br/>role: reviewer"]
  review -- "changes requested<br/>(max_rounds: 2)" --> build
  review -- "approved" --> done(["review_approved"])
```

### Every step key

A step names exactly one of `role`, `parallel`, `delegate`, `orchestrate`,
`signoff` or `check`. Everything else is optional.

| Step key | In one line | Read more |
|---|---|---|
| `id` | The step's name in inputs, receipts and resume | [Steps](#steps) |
| `role` | One role does the step | [Steps](#steps) |
| `parallel` | Several read-only reviewers look at one snapshot at the same time | [Parallel groups](#parallel-groups) |
| `delegate` | A lead role hands tasks to parallel workers: web research, or editing with `mode: edit` | [Delegate steps](#delegate-steps), [Parallel editing](#parallel-editing) |
| `orchestrate` | A lead role decides turn by turn which of your agents does what | [Dynamic workflows](orchestrate.md) |
| `signoff` | The flow waits for a person to approve an artifact | [Sign-off steps](#sign-off-steps) |
| `check` | Garuda runs a command, with no agent, and the flow branches on pass or fail | [Check steps](#check-steps-run-a-command-and-branch-on-pass-or-fail) |
| `inputs`, `outputs` | The typed artifacts a step reads and must write | [Artifacts](#artifacts-inputs-and-outputs) |
| `write_policy` | `no-edits` makes the step read-only | [Read-only steps](#read-only-steps) |
| `prompt` | The step's own instructions | [Prompting](prompting.md#the-step-prompt-key) |
| `review` | The flow's last step reviews this one, for a limited number of rounds | [Review loops](#review-loops) |
| `retries` | Extra attempts when the step fails | [Retries](#retries) |
| `on_result`, `max_hops` | The step to run next for a result, and how often | [Branch on a step result](#branch-on-a-step-result) |
| `requirements_gate` | Stop after a parallel group when a plan requirement is unmet | [Combined requirements](#combined-requirements) |
| `repeat_watch` | End a step that repeats one failing tool call | [Protections](#protections-flowsprotections) |
| `limits`, `long_run` | Deadlines, a silence watchdog and a multi-turn loop | [Long-running steps](long-running-steps.md) |

A flow itself may set `description`, `isolation`
([shared or worktree](#isolation-shared-or-worktree)), `infra_wait`
([Infrastructure failures](recovery.md#infrastructure-failures-network-provider-harness-exit)),
`repeat_watch`, and `limits` and `long_run` as defaults for its steps.

### What is off until you turn it on

| Feature | Turn it on with | Where |
|---|---|---|
| [Parallel editing](#parallel-editing) (`delegate` with `mode: edit`) | `approvals.parallel_edits: true` | Your user `garuda.yaml` |
| [Sign-off steps](#sign-off-steps) | `approvals.signoff_steps: true` | Your user `garuda.yaml` |
| [Orchestrate steps](orchestrate.md) | `flows.orchestrate: true` | Your user `settings.yaml` |
| [Branching](#branch-on-a-step-result) (`on_result`) | `flows.branching: true` | Your user `settings.yaml` |
| [Check steps](#check-steps-run-a-command-and-branch-on-pass-or-fail) | `flows.branching: true` and `flows.check_steps: true` | Your user `settings.yaml` |
| [Protections](#protections-flowsprotections) (watchdog, waits, one read-only retry) | `flows.protections: true` | Your user `settings.yaml` |

A project file can never turn these on.

## A complete annotated flow

```yaml
# ~/.agent/garuda.yaml (roles scout, planner, coder, security, tests and reviewer defined above)
flows:
  feature:
    description: Scout, plan, build, audit in parallel, then review.  # shown by `garuda flow list`
    isolation: worktree               # run in the flow's own Git worktree (default: shared)
    limits: {silence_min: 30}         # default for every step: stop an ACP step silent for 30 min
    steps:
      - id: scout                     # ids name steps in inputs, receipts and resume
        role: scout
        write_policy: no-edits        # read-only step: Garuda checks nothing changed
        outputs: [notes]
        prompt: List the modules the task touches and how they are tested.
      - id: plan
        role: planner
        write_policy: no-edits
        inputs: [notes]               # the latest earlier notes
        outputs: [plan]
        retries: 1                    # one more attempt if the step fails or gives no plan
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        limits: {deadline_min: 240}   # this step's wall-clock budget, in minutes
      - id: audit                     # a parallel group: read-only reviewers of one snapshot
        parallel: [security, tests]
        inputs: [patch]
        outputs: [findings]
      - id: fix
        role: coder
        inputs: [patch, findings]     # every member's findings
        outputs: [patch]
        review: {by: reviewer, max_rounds: 2}   # the last step reviews this one
      - id: review                    # the terminal reviewer: last step, outputs review
        role: reviewer
        write_policy: no-edits
        inputs: [plan, {type: patch, from: fix}]
        outputs: [review]
        prompt: Check every requirement in the plan against the code, not the summary.
```

This flow is valid as written (the external `security` and `tests` roles must
be `permissions: readonly`; see [Parallel groups](#parallel-groups)). It cannot
run as a [checked flow](checked-flows.md) unless `approvals.owned_shapes` is on,
because it has a parallel group and `retries`.

## Steps

| Step key | Meaning |
|---|---|
| `id` | The step's name, unique in the flow. Default `<role>-<N>` (`group-<N>` for a group, `delegate-<N>` for a delegate step, `orchestrate-<N>` for an orchestrate step, `signoff-<N>` for a sign-off step, `check-<N>` for a check step), N being the 1-based position |
| `role`, `parallel`, `delegate`, `orchestrate`, `signoff` or `check` | Exactly one: a role name, a list of 1 to 16 roles ([Parallel groups](#parallel-groups)), a lead and a worker role ([Delegate steps](#delegate-steps), or [Parallel editing](#parallel-editing) with `mode: edit`, off by default), a lead that splits the task among agents you list ([Dynamic workflows](orchestrate.md), off by default), a wait for a person ([Sign-off steps](#sign-off-steps), off by default), or a command Garuda runs with no agent ([Check steps](#check-steps-run-a-command-and-branch-on-pass-or-fail), off by default) |
| `inputs` | Artifacts from earlier steps ([Artifacts](#artifacts-inputs-and-outputs)) |
| `outputs` | Artifacts this step must end its answer with |
| `write_policy` | `no-edits` makes the step read-only ([Read-only steps](#read-only-steps)) |
| `prompt` | The step's own instructions, up to 4,000 characters ([Prompting](prompting.md#the-step-prompt-key)) |
| `review` | Have the last step review this one ([Review loops](#review-loops)) |
| `retries` | 0 to 10 extra attempts on failure ([Retries](#retries)) |
| `on_result` | The step to run next for a result Garuda measured ([Branch on a step result](#branch-on-a-step-result)) |
| `max_hops` | 1 to 10: how many times this step's routes may be taken ([Branch on a step result](#branch-on-a-step-result)) |
| `requirements_gate` | A parallel group that reads a `plan` only. `true` stops the flow when a plan requirement is unmet in the group's combined requirements table; off by default ([Combined requirements](#combined-requirements)) |
| `repeat_watch` | `true` or `false`: end an ACP step that repeats one failing tool call ([Protections](#protections-flowsprotections)) |
| `limits`, `long_run` | Deadlines, silence watchdog and a multi-turn loop ([Long-running steps](long-running-steps.md)) |

A flow has 1 to 32 steps and may also set `description`, `isolation`,
`infra_wait`, and `limits`, `long_run` and `repeat_watch` as defaults for its
steps (a step's own keys win; `limits` and `long_run` are merged key by key). A step cannot be a flow: nested flows are refused. Every
role a step names must exist; a flow that needs an undefined role refuses and
lists the roles it needs, and `garuda flow list` shows them as
`undefined roles: …`.

!!! note "When a step counts as done"
    A step is recorded `done` only when its harness ended the turn normally
    and the answer holds every declared output. A turn the harness refused
    stops the flow with `flow.step_refused` and is never retried. With
    [`flows.protections`](#protections-flowsprotections) on, a turn cut off at
    an output or request limit gets one continuation, then stops with
    `flow.step_cut_off` ([Cut-off turns](long-running-steps.md#cut-off-turns)).

## Artifacts: inputs and outputs

Steps hand each other typed **artifacts** and nothing else. The types are
`plan`, `patch`, `review`, `findings`, `notes` and `summary`. A step's output
becomes an artifact only in this envelope at the end of its answer; Garuda's
prompt asks for it:

```text
<garuda-artifact type="plan">
1. ...
</garuda-artifact>
```

- Only top-level blocks count, and the last block of a type wins. A stray
  closing tag, an unclosed block or a block whose text is not valid Unicode
  (a lone surrogate) stops the step with `flow.artifact_malformed`; a block over 64,000 characters with
  `flow.artifact_too_large`; a missing one with `flow.output_missing`. An
  external step first gets one [repair turn](long-running-steps.md#the-repair-turn).
- Secrets in an artifact are replaced with `[REDACTED:<kind>]` before it is
  stored. Garuda stores each artifact once with its digest and checks it again
  before the next step reads it.
- A `patch` is a short summary of the change, not a diff. A step that takes a
  `patch` also gets Garuda's own diff of the step that made it
  ([Prompting](prompting.md#garudas-diff-of-a-patch)).
- `patch`, `review` and `findings` describe the workspace. Once the workspace
  changes, a later step reading one is refused with `flow.input_stale`, with
  one exception: a step that may edit, or that writes a `plan`, may still read
  an older `patch`, with a note that the workspace has moved on.

Every input must be an output of an earlier step; otherwise the flow is
refused when it loads, with the path of the entry. A plain type takes the
latest earlier artifact of that type; after a parallel group, every member's.

### Name the producer of an input

When two earlier steps output the same type, name the one you want:

```yaml
steps:
  - {id: scout-api, role: scout, write_policy: no-edits, outputs: [notes]}
  - {id: scout-web, role: scout, write_policy: no-edits, outputs: [notes]}
  - {id: reviews, parallel: [r1, r2], outputs: [review]}
  - id: plan
    role: planner
    inputs: [{type: notes, from: scout-api}, {type: notes, from: scout-web},
             {type: review, from: "reviews:r2"}]
    outputs: [plan]
```

`from` is an earlier step id that declares that output. A group's id delivers
every member's artifact; `GROUP:ROLE` (quoted in flow-style YAML) delivers one
member's. When the named step ran more than once, its latest attempt counts. A
step asks for a type either plainly or by producer, never both, and names each
producer once. A terminal reviewer may only name steps that run before or are
the reviewed step.

## Read-only steps

`write_policy: no-edits` on a step or its role, or a role with
`permissions: readonly`, makes a step read-only:

- Its prompt gives your task as the overall task, says the step is read-only
  and what its job is (notes, a plan or a review), and asks it not to change
  files.
- Its requests to change files or run changing commands are refused. On an
  external harness it runs in [Docker confinement](roles.md#read-only-roles-run-in-docker);
  on the native harness, with read-only permissions.
- Afterwards Garuda compares the workspace with a manifest taken before (every
  file, ignored ones included, and the repository's refs, `HEAD`, hooks, config
  and index). If anything differs, the flow stops with `flow.no_edits_changed`,
  the step's output is withheld and the changes are left for you to inspect.
  A `garuda flow resume` refuses while that change is still there and never
  reverts it (#1217). This is a guardrail, not confinement.

An agent that still tries to edit and ends its turn when denied fails the step
with `flow.step_failed`, and the message says it tried to change files in a
read-only step.

## Review loops

```yaml
steps:
  - {id: build, role: coder, outputs: [patch], review: {by: reviewer, max_rounds: 2}}
  - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

`review` is written on the reviewed step and done by the flow's **last** step.

| Key | Meaning |
|---|---|
| `by` | Required. The role of the last step, which must output `review`. A step cannot review itself |
| `max_rounds` | 0 to 10, default 1: how many times the reviewed step may run again with the findings. `2` allows three rounds |
| `gate` | `strict` (default) derives severity from what a finding says; `labels` trusts the reviewer's labels |
| `independent` | `true` (default) refuses a reviewer on the same harness and model as the reviewed role, one of its fallbacks or a role it may consult (`flow.review_not_independent`). `false` waives the check and the flow is labelled so |
| `verify_reported_model` | `false` (default) records what the harnesses reported running; `true` also refuses a reviewer whose harness reported a model the reviewed step reported on the same runtime. See [reported models](#reported-models) |

The reviewer answers with a `review` block of plain lines: the verdict, one
line per requirement of the task (`met`, `unmet` or `unverified`, with
evidence), then the findings:

```text
verdict: changes
requirements:
- R1 met: status is observable; test_status covers it
- R2 unmet: retry delay is not configurable; config.py still hard-codes 2s
findings:
- [major] the retry loop never ends
- [nit] typo in the help text
```

A requirement id is `R` and one to three digits, with an optional single
lowercase letter for a sub-requirement (`R3a`, `R12b`). A suffixed id is a
requirement of its own: it has its own ledger line and gate status, a finding
cites it by that id (`R3a` does not cite `R3`), and in a parallel group's
requirements table it is a separate row sorted after its parent. `R3A` and
`R3ab` are refused with `flow.review_invalid`.

A `blocker` or `major` finding requests changes; only the reviewed step runs
again, with the findings, then the reviewer looks again. Under `gate: strict`,
an `unmet` requirement, or a minor finding that states a check fails or a
requirement is not met, also requests changes. To approve, the reviewer writes
`verdict: approve` and `findings:` with nothing after it. A review that does
not parse stops the flow with `flow.review_invalid`. The flow ends
`review_approved` or, after the last round, stops with
`flow.review_changes_requested`. Garuda freezes a
[review packet](prompting.md#review-packets) for each review. A review is not
verification: add [checks](checked-flows.md).

In a checked flow (`--check` or configured `checks`) the reviewer cannot run
commands, so the review packet lists the check commands and says that Garuda
runs exactly those after the review, under its own control, and that their
result gates the flow. The reviewer does not block on missing test or lint
evidence for them: it marks a requirement they would show `unverified`, which
does not block. A flow without checks gets the packet and prompt as before.

### Reported models

The independence check compares configured and launched identities. A harness
can still run a different model than the one configured (a silent fallback), so
Garuda also records the model each harness *reported* for the reviewer session
and for every attempt of the reviewed step:

??? note "How reported models are recorded and compared"

    - **Source.** The model in the session's usage updates (the last model of each
      usage segment, from ACP `usage_update` reports): the model that ran. Only a
      session whose usage updates named no model falls back to the model the agent
      confirmed selecting, so a reviewer that asked for `haiku` but ran sonnet is
      judged as sonnet. `sessions show` gives the model that ran as `reported_model`
      and the model asked for as `requested_model`.
    - **Unknown.** A harness that reports no model (Codex today) is recorded as
      `reported: unknown`. Unknown never matches and never blocks; the record says
      `check: not_possible`.
    - **Normalisation.** Names compare as lower-case tokens split on `- . _ : / @`,
      dropping a trailing `[...]`, 8-digit dates and `latest`. Equal token lists
      match, and so does a shorter list with a letter that is a contiguous run of
      the longer one: `sonnet`, `anthropic/claude-sonnet-5-5` and
      `claude-sonnet-5-5-20261101` all equal `claude-sonnet-5-5`. The rule errs
      toward "same", so an alias is never a mismatch and a match fails closed.
    - **Facts.** `model_mismatch` is set on a session whose reported model is not
      its configured model. A match is a reviewer report equal to a report of a
      reviewed attempt on the same runtime.
    - **Decision.** Only with `verify_reported_model: true` does a match make the
      review `not_independent` (`flow.review_not_independent`, checked after the
      reviewer ran). Off, the decision is today's. `independent: false` still waives.

    The facts are in the flow's `review.independence.reported` (`garuda flow show
    --json`); `garuda flow show` prints a line for each `model_mismatch`, a match
    and a check that was not possible:

    ```yaml
    - {id: build, role: coder, outputs: [patch],
       review: {by: reviewer, verify_reported_model: true}}
    ```

    ```text
      model_mismatch: reviewer configured claude-opus-5-5, harness reported claude-sonnet-5-5
      reported model match: reviewer claude-sonnet-5-5 and reviewed attempt 1 claude-sonnet-5-5 on claude-code (refused the review)
    ```

    Not done yet: reading the full ACP event trail (a model switch inside one usage
    segment can be missed), reported models of consult sessions and of parallel
    group members, a curated alias table, a user-level default for the flag,
    dashboard rendering, turning the flag on by default, and Codex model reporting.

## Parallel groups

```yaml
steps:
  - {id: build, role: coder, outputs: [patch]}
  - {id: audit, parallel: [security, tests], inputs: [patch], outputs: [findings]}
  - {id: merge, role: lead, inputs: [patch, findings], outputs: [summary]}
```

A parallel group runs 1 to 16 roles at the same time as **read-only reviewers
of one snapshot** of the workspace. A native member runs read-only; an
external member must be a `permissions: readonly` role, which runs in Docker
confinement (`flow.parallel_reviewer_not_readonly` otherwise). A later step
receives every member's artifact, each labelled with its member
(`from="audit:security"`). A group cannot be reviewed, retried, `no-edits`,
`long_run` or given a `prompt`. A checked flow refuses a group
(`flow.parallel_verification_unavailable`), and so does a dashboard start,
unless [`approvals.owned_shapes`](checked-flows.md#parallel-groups) is on.

### Combined requirements

Each member of a group with a `review` or `findings` output writes a
requirements ledger: a `review` block as in [Review loops](#review-loops), and a
`findings` block starts with one:

```text
requirements:
- R1 met: the endpoint exists; curl returns 200
- R2 unmet: errors are logged; nothing is logged on a 500
findings:
- [major] R2: the 500 handler swallows the error
```

After the group, Garuda reads each member's stored artifact and builds one
table itself; no agent writes it. A row joins the members' entries by
requirement id, so what an id means matters:

- **With a plan** (`basis: plan`). When the group reads a `plan` whose
  `requirements:` section numbers R1, R2, ... (as every plan is asked to),
  each member is told to number its ledger with the plan's ids. The rows are
  exactly the plan's ids, in its order. An id a member gives that the plan does
  not number is listed apart as an unknown id and never combined.
- **Without one** (`basis: independent`). No plan, or a plan that numbers no
  requirement: each member chose its own ids from the task, so reviewer A's R2
  may be reviewer B's R3. The rows are every id any member listed, and
  `flow show`, the dashboard and the fact all say the ids are independent.
  Compare each reviewer's requirement text before trusting a row.

For each row the table keeps the status each member gave it, that member's
requirement text (cut to 80 characters), and a combined status by the
strictest rule: `unmet` over `unverified` over `met`. A requirement a member
did not list is `missing` for that member and counts as `unverified`. The table
is kept in the group's receipt with the digest of every artifact it was read
from (the plan's too) and its own digest. `garuda flow show` prints it under
the group:

```text
  reviews (attempt 1): done; outputs: findings, findings; 4.2s
    requirements (combined from 2 reviewers' ledgers, strictest wins; ids from the plan (step plan)): 1 met, 1 unmet, 1 unverified
      R1  met         reviewer met "the endpoint exists; curl returns 200", second-reviewer met "the endpoint exists; checked the route"
      R2  unmet       reviewer unmet "errors are logged; nothing is logged on 500", second-reviewer met "errors are logged; logger.error in handler"  (disagree)
      R3  unverified  reviewer met "docs updated; README section present", second-reviewer missing  (disagree)
      unknown id: second-reviewer R9 unmet "rate limiting; not in the plan" (not in the plan; not combined)
```

`garuda flow show --json` and `garuda flow export` carry it as the attempt's
`requirements` (`basis`, `plan`, `reviewers`, `sources`, `rows`, `unknown`,
`counts`, `digest`, `verified`, `gate` and `gate_reason`), and the dashboard
draws it under the attempt. A later step that reads the group's `findings` or
`review` (the `lead` of `dual-review`) gets the table as a `[garuda]` fact after
the fenced artifacts, with its basis: requirement ids, statuses and role names
only, never the ledgers' text. A table that does not match its digest or its
group's artifacts refuses that step (`flow.input_forged`). A group whose members
wrote no ledger has no table, and nothing about it changes.

**The gate.** `requirements_gate: true` on the group stops the flow right after
it when a plan requirement's combined status is `unmet`, with
`flow.requirements_unmet`; the message names each one and every member's
status. Off unless set. It needs shared ids, so it is refused when the
configuration loads (`config.invalid`) unless the group reads a `plan`, and
also on a step that is not a parallel group, on a group without a `review` or
`findings` output, and on a group that reads a `patch`, `review` or `findings`
from an earlier step (after you fix the workspace, a resumed group would refuse
that input as stale, `flow.input_stale`).

At run time the gate never stops on data it cannot judge: when the plan numbers
no requirement, or no member wrote a ledger, it records `not_run` with the
reason (`gate not_run (...)` in `flow show`) and the flow continues. An unknown
id, a `missing` or an `unverified` requirement does not stop the flow either.
The stopped attempt keeps its table and its gate result. Fix the workspace, then
`garuda flow resume FLOW`: the group runs again on a new snapshot and reads the
same plan (a plan describes the task, so it is not stale when the workspace
changes), and the next step only reads the new attempt's artifacts.

The packaged `dual-review` has no plan, so it cannot take the gate; add a plan
step before the group in your own flow:

```yaml
flows:
  planned-review:
    steps:
      - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
      - {id: reviews, parallel: [reviewer, second-reviewer], inputs: [plan],
         outputs: [findings], requirements_gate: true}
      - {id: merge, role: lead, write_policy: no-edits, inputs: [findings], outputs: [summary]}
```

The gate is a key of the group, not of `review`, because `review` names the
flow's last step reviewing a step, and a group cannot be reviewed.
`team-build`'s `audit` group reviews the build's patch, so it cannot be gated;
its fix step receives the table instead.

## Delegate steps

```yaml
steps:
  - id: research
    delegate: {lead: lead, worker: researcher, citer: citer, max_workers: 4, max_rounds: 2}
    outputs: [notes, summary]
```

A delegate step is for web research. Its **lead** role writes a list of 1 to
`max_workers` tasks; Garuda runs one **worker** session per task in parallel,
each returning `notes`; the lead then starts another round or writes the
`summary`, for at most `max_rounds` worker rounds. With the optional **citer**
role, one more session adds citations from the notes to the summary, and the
cited summary is the step's `summary`. A later step that takes `notes`
receives every worker's notes. The packaged `research` flow is this step.

`max_workers` is 1 to 16 (default 4), `max_rounds` 1 to 5 (default 2), and
their product at most 30. `outputs` is `[notes, summary]` (the default) or
`[summary]`. `inputs` and `prompt` go to the lead on every turn; `limits` apply
to each session. A research delegate step cannot set `write_policy`, `review`,
`retries` or `long_run`, and a later step cannot name one of its sessions with
`from: "STEP:MEMBER"`.

Its sessions run on the host, not in Docker, each in an empty scratch
directory under a guardrail: the lead's and the citer's requests are denied,
a worker may only search the web and fetch public pages, and your workspace
must be unchanged afterwards. The lead, worker and citer must be `claude` roles
with `permissions: smart` (`flow.delegate_role_unsupported`). A checked flow and
a dashboard start refuse a delegate step unless you set
`approvals.owned_delegate: true` in your user `garuda.yaml`
(`flow.delegate_verification_unavailable`;
[delegate steps in a checked flow](checked-flows.md#delegate-steps-in-a-checked-flow),
[dashboard starts](../guides/web-dashboard.md#flows)). How a round works, what each
session is told, the guardrail's limits and the cost are in
[Research flows](research-flows.md).

A later ordinary step that takes `notes` or `summary` from a delegate step
reads text built from web pages. It arrives fenced, but that step runs in your
workspace with its own role's permissions, outside the guardrail: keep such a
role in an ask-before-change mode (`permissions: smart` with
`harness_mode: default`, no `approvals.allow`) unless you mean it to edit.

## Parallel editing

A delegate step with `mode: edit` splits one task between several agents that
edit at the same time. The lead writes a list of tasks, each with the paths it
may change; one worker per task edits its own copy of your workspace; when
every worker has finished, Garuda combines their changes into your workspace.
No model does the combining. It is off by default; turn it on in your user
`~/.agent/garuda.yaml`:

```yaml
approvals:
  parallel_edits: true
harnesses:
  codex: {max_parallel: 3}
roles:
  lead:     {harness: codex}
  coder:    {harness: codex, permissions: auto}
  reviewer: {harness: claude, write_policy: no-edits}
flows:
  split-build-review:
    isolation: worktree
    steps:
      - id: build
        delegate: {mode: edit, lead: lead, worker: coder, max_workers: 3}
        outputs: [notes, patch]
        limits: {deadline_min: 60}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
```

While `approvals.parallel_edits` is off, a flow with such a step is refused
when the configuration loads (`config.parallel_edits_disabled`), and a run
that gets past that check stops before any session starts
(`flow.parallel_edits_disabled`). A project `garuda.yaml` may turn it off but
never on (`config.project_widening`).

How one attempt runs:

1. Garuda copies your workspace once: committed, changed and untracked files,
   but not files Git ignores. The lead and every worker each get their own copy
   in a fresh Git repository, in a folder with a random name under the flow's
   folder, with no link back to your repository.
2. The lead reads its copy and ends with a `tasks` block. Each task has the
   keys `id`, `objective`, `output_format`, `paths` and `boundaries`. `paths` is
   a JSON list of 0 to 16 relative files or folders that task may change: no
   absolute path, no `..` and nothing inside `.git`. No two tasks may share a
   path or have one inside the other's. An empty list is a task that only
   answers in notes. A list Garuda cannot use gets one repair session, then
   `flow.tasks_invalid`.
3. One worker session per task runs, up to `harnesses.<name>.max_parallel` at
   once. Each worker runs with its own role's harness, permissions, harness mode
   and `approvals.allow`, in its own copy, and ends with a `notes` block (it gets
   one repair turn for a missing block).
4. Garuda checks each worker's copy. A worker fails when it gave no notes,
   changed a file outside its paths, changed `.gitignore`, `.gitattributes`,
   `.gitmodules` or a symlink, or left a copy Garuda cannot read, or when
   Garuda's own copy of your workspace was changed (`combine.base_tampered`).
   If any worker
   failed, nothing is applied and the step stops with `flow.step_failed` (cause
   `delegate.workers_failed`, with the reason, such as `combine.out_of_scope`).
   `garuda flow resume` runs only the failed workers again and keeps the
   finished ones.
5. The lead writes a `summary` block from the workers' notes.
6. Garuda checks that no session changed your workspace (otherwise
   `flow.no_edits_changed`: the attempt is withdrawn and nothing is applied)
   or its own copy of it (`combine.base_tampered`), saves the `patch` output,
   then writes all the workers' changes into your working tree at once. It
   makes no commit, branch or index change. If your workspace changed in the
   meantime, nothing is applied (`combine.stale_base`). If writing fails, Garuda
   copies your workspace again: when it is unchanged, nothing was applied and
   the step stops like any refusal; when part of the work was written, the
   attempt is quarantined and never run again.

The step's `patch` output lists each task's changed files and the lead's
summary. A later step that takes `patch` also gets Garuda's own diff of
everything the workers changed. `notes` (optional) are the workers' notes.

| `delegate` key with `mode: edit` | Meaning |
|---|---|
| `mode` | `edit`. Leave it out for a research step |
| `lead`, `worker` | Required role names |
| `max_workers` | 1 to 8, default 3: the most tasks the lead may write |
| `max_rounds` | Only 1: one round of workers per attempt. This is not the number of review rounds, which is `review.max_rounds` |

`outputs` is `[notes, patch]` (the default) or `[patch]`. `inputs`, `prompt`
and `limits` work as on a research step; a worker that runs past its limit is
a failed worker. The step may set `review` ([Review rounds](#review-rounds-on-a-parallel-editing-step)).
It cannot set `retries`, `long_run`, `write_policy`, `on_result` or a `citer`.
A resume reuses the lead's tasks
and the finished workers only when the task, the settings and your workspace
are unchanged and each stored change still applies to it; otherwise the step
runs again from the start.

Limits:

- Your workspace must be a Git repository. Submodules, sparse checkouts,
  filter drivers such as Git LFS, more than 50,000 files or more than 512 MB
  are refused before any session starts (`flow.delegate_workspace_unsupported`).
- Ignored files, such as installed dependencies and build output, are not
  copied, so a worker may be unable to build or run tests in its copy.
- Two tasks can never change the same file. Wiring the pieces together is the
  job of a later ordinary step.
- This is separation, not confinement. A worker runs on your machine with its
  role's permissions and can write anywhere your user can, including another
  worker's copy (it can find it by listing the flow's folder) and Garuda's
  records. Garuda detects changes to your workspace and to its own copy of it,
  not to other places.
- Lead and worker must be external harness roles (not the native harness) and
  not read-only (`flow.delegate_role_unsupported`).
- Nobody answers the lead's or a worker's approval requests, whether you run
  the flow in a terminal or unattended: a request its role's `approvals.allow`
  does not approve is denied and recorded. Give the worker role a permissions
  mode or `approvals.allow` that lets it edit.
- A checked flow (`--check`, Linux) and a dashboard start run it only with
  `approvals.owned_delegate: true` in your user `garuda.yaml`
  (`flow.delegate_verification_unavailable` otherwise): each session is then a
  supervised worker in its own copy, and the step's evidence is taken after the
  combine ([delegate steps in a checked flow](checked-flows.md#delegate-steps-in-a-checked-flow),
  [dashboard starts](../guides/web-dashboard.md#flows)). A dashboard flow always
  runs in the dashboard's checkout, and the combine is refused
  (`flow.workspace_changed`) if that folder was replaced since the start.
- Put the reviewer directly after the step, as above, to review all the merged
  work. A read-only step may not read a `patch` from before the workspace moved
  on (`flow.input_stale`), and a review loop on a later editing step reviews
  that step's own changes only.
- An interrupted combine (a crash, Ctrl-C, or a write that fails partway, such
  as a read-only file or a full disk, while Garuda writes the changes or its
  record of them) leaves the attempt quarantined, never replayed, and the
  step is never run again: `garuda flow resume` stops with
  `flow.quarantined`. Inspect your workspace (`git status`), then start a new
  flow. What Garuda keeps on disk is listed in
  [Recovery](recovery.md#parallel-editing-leftovers).
- A second guard backs this up: before any session of a new attempt, Garuda
  checks the step's records for an earlier attempt that may have written its
  changes. If one exists (and, with `review`, the reviewer did not ask for
  changes to exactly that attempt), the step stops with
  `flow.delegate_combine_recorded` and no session starts. You only see this
  code when Garuda's records disagree with each other, for example a review
  checkpoint that does not match the step's receipts.

### Review rounds on a parallel editing step

Put `review` on the step to have the last step review the merged work, as for
a role step ([Review loops](#review-loops)):

```yaml
      - id: build
        delegate: {mode: edit, lead: lead, worker: coder, max_workers: 3}
        outputs: [notes, patch]
        review: {by: reviewer, max_rounds: 2}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
```

When the reviewer requests changes, the whole step runs again as the next
round, on top of the work already applied:

1. The lead plans again. It gets the reviewer's findings, fenced as data, and
   your workspace as it now is, with the earlier rounds' changes in it.
2. New workers run on the lead's new tasks, each in a fresh copy of the
   workspace. A worker sees only the task the lead gives it, never the
   findings.
3. Garuda combines and applies their changes as in round 1, all or nothing.
4. The reviewer reviews again. Its packet covers every round's changes from
   before round 1, not only the last round's.

Nothing from an earlier round is reused: not the lead's tasks, not a worker's
changes. A round costs a full attempt: up to `max_workers + 4` sessions for
the lead and workers, then one reviewer session. With `max_workers: 3` and
`max_rounds: 2`, that is at most 21 step sessions and 3 reviewer sessions.

The `review` keys are those of a role step. `by` may not be the lead's or
the worker's role (a step cannot review itself), and `independent: true` (the
default) refuses a reviewer on the same harness and model as the lead, the
worker, one of their fallbacks or a role they may consult
(`flow.review_not_independent`), before the first session and again after
each review from what actually ran.

With [`garuda flow follow`](publish-and-follow.md), a round started by failing
CI checks or pull request comments is a new flow in the same worktree: its
lead gets the checks and comments fenced as data, and its workers and the
reviewer do not.

Two different "rounds": `delegate.max_rounds` is how many rounds of workers
one attempt runs (only 1); `review.max_rounds` is how many times the whole
step may run again after a review asks for changes (0 to 10, default 1).

A round's work is applied once. `garuda flow resume` after a round was applied
goes on to the reviewer and never runs that round again. A new round starts
only on the reviewer's recorded request for changes to exactly the previous
round's work. An attempt interrupted while writing its changes is quarantined,
so a resume stops with `flow.quarantined` and no later round runs. After the
last round the flow stops with `flow.review_changes_requested`, and a resume
refuses (`flow.review_unresolved`): start a new flow.

## Sign-off steps

A sign-off step makes the flow wait for you between two steps: "show me the
plan before the expensive build". It is off by default; turn it on in your
user `~/.agent/garuda.yaml`:

```yaml
approvals:
  signoff_steps: true
flows:
  gated:
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: approve
        signoff: {artifact: plan, timeout_min: 240, max_rounds: 1}
      - {id: build, role: coder, inputs: [plan], outputs: [patch]}
```

While `approvals.signoff_steps` is off, a flow with a `signoff` step is refused
when the configuration loads (`config.signoff_disabled`). A project
`garuda.yaml` may turn it off but never on (`config.project_widening`).
The packaged [`gated-build`](starters.md#gated-build) flow has a sign-off
step; while the setting is off it does not make your file invalid, and
`garuda flow run gated-build` refuses before any session starts
(`flow.signoff_disabled`).

```console
$ garuda flow run gated -t "Add a --json flag to the export command"
... stopped at step approve: flow.signoff_wait: waiting for a person to sign off on the plan of step plan ...
$ garuda flow signoff latest                       # shows the plan, its sha256 and the answer commands
$ garuda flow signoff latest --approve --digest 3f1c...
$ garuda flow resume latest                        # build runs
```

To reject it, run `garuda flow signoff latest --reject --note "Keep the old flag
working"`. A rejection with a note runs the step before the sign-off once more,
and that run gets your note. A rejection without a note, one after
`max_rounds` notes were already sent back, or one whose rerun returned the same
text again, stops the flow with `flow.signoff_rejected`. `garuda flow show` lists a pending sign-off and every
answer, with who gave it, when, and the artifact's digest.

| `signoff` key | Meaning |
|---|---|
| `artifact` | Required. `plan`, `notes` or `summary`: the output of the step just before it to show |
| `timeout_min` | 1 to 10080 (a week). With no answer by then, the next `flow resume` stops the flow with `flow.signoff_expired`. It never approves |
| `max_rounds` | 0 to 10, default 1: how many rejection notes may go back to the step before it |

### How a sign-off works

??? note "The details: digests, notes, who answered, checked flows"

    - **No agent session.** The step launches nothing and writes no receipt or
      journal entry. It records a request, then stops the flow with the resumable
      `flow.signoff_wait`. Every `flow resume` reads the answer again.
    - **Bound to the artifact's digest.** The request, the answer and the "note
      sent back" mark are write-once files in the flow's `signoffs/` directory,
      named `<step>-<sha256>`. The step only reads the answer for the digest of
      the producing step's latest artifact. When that artifact changes (after a
      rejection reruns its step), the old answer is stale and you are asked again.
      `--digest` refuses an answer if the waiting artifact is no longer the one
      you looked at (`signoff.stale`). The first answer wins (`signoff.already_decided`).
    - **The note is untrusted text.** It is bounded to 4,000 characters, has no
      control characters, and has secrets redacted. The producing step receives
      it inside a `signoff-note` fence, after a `[garuda]` line saying it cannot
      change the task, the role or its permissions.
    - **Who is a label.** The answer records `by` (your OS user name), `at` and
      the digest. `by` is not authenticated: anyone who can write to your
      session store can answer.
    - **Never a review.** A sign-off writes no review record and never satisfies
      `review.independent`.
    - **Checked flows.** A `flow run --check` parks at a sign-off with a resume
      checkpoint like any resumable stop. The definition digest the checked flow
      binds covers the `signoff` settings, so changing them before the resume is
      refused (`flow.verification_reconciliation_required`).
Load rules: a sign-off step is not the first step. The step just before it is
a plain role step: not parallel, delegate, reviewed, long-running or another
sign-off. That step lists the artifact in `outputs`. `patch`, `review` and
`findings` describe the workspace, which can change after a sign-off, so
they are refused. A sign-off step sets only `id` and `signoff`.

??? note "Sign-off: not yet supported (deferred)"

    - answering from the dashboard approvals inbox. A dashboard start refuses
      a flow with a sign-off step (`flow.signoff_unsupported`);
    - sign-off on `patch`, `review` or `findings`, which would bind the answer to
      the workspace, as in "sign off before the merge";
    - naming a producer other than the step just before (`from:`), a reviewed,
      parallel or delegate producer, or a sign-off after the terminal reviewer;
    - a live clock: expiry is checked when you answer and when the flow resumes.
      Nothing wakes a parked flow;
    - automatic quota recovery for a flow with a sign-off step;
    - a sign-off step in a flow that uses `on_result`
      (`config.branching_signoff_unsupported`,
      see [Branch on a step result](#branch-on-a-step-result));
    - an authenticated `by`.
## Retries

`retries: N` (0 to 10) runs a plain step again, up to N more times, when it
failed (`flow.step_failed`), gave no required artifact
(`flow.output_missing`), gave one that was too large or malformed, or was cut
off at an output or request limit (`flow.step_cut_off`). Each attempt has its
own number and receipt, and a retried attempt's prompt says an earlier attempt failed and its edits may already be in the workspace. With
[`flows.protections`](#protections-flowsprotections) on, the note also carries
why the last attempt failed: its stop code and error text, as data
([How Garuda assembles the prompt](prompting.md#how-garuda-assembles-the-prompt)).
Refusals, `flow.no_edits_changed`, interruptions, `flow.quota_wait` and
limit stops are never retried. With `infra_wait: true` on the flow, an attempt
that stopped with `flow.infra_wait` (a network, provider or harness-crash
failure, see [Infrastructure failures](recovery.md#infrastructure-failures-network-provider-harness-exit))
does not count against `retries`.

`retries` is refused on a parallel group, a reviewed step (use
`review.max_rounds`) and the terminal reviewer of a reviewed flow. A flow
under automatic quota recovery refuses a flow that sets it
(`flow.retries_unsupported`), and so does a checked flow unless
[`approvals.owned_shapes`](checked-flows.md#retries-parallel-groups-and-branching)
is on. A `flow resume` after the retries ran out runs
the step once more. With [`flows.protections`](#protections-flowsprotections) on,
a read-only plain step that sets no `retries` gets one automatic retry.

## Protections (`flows.protections`)

The user-level setting `flows.protections: true` (global `settings.yaml`, off by
default, never read from a project file) gives a flow that does not say otherwise:

- a silence watchdog on ACP steps: stopped after 30 minutes without a message
  from the harness, 120 while a tool call runs ([long-running steps](long-running-steps.md));
- `infra_wait` ([recovery](recovery.md#infrastructure-failures-network-provider-harness-exit));
- one automatic retry of a failed read-only plain step (`write_policy: no-edits`
  on the step or role, or a role with `permissions: readonly`), with the usual
  retry note in its prompt;
- an ACP step that repeats one failing tool call is ended after the fifth
  identical failure, given one fresh harness session, and paused with
  `flow.step_repeated_failure` if it happens again
  ([long steps](long-running-steps.md#a-tool-call-that-keeps-failing)).
  `repeat_watch: false` on the flow or on a role step turns this off for it, and
  `repeat_watch: true` turns it on without the switch (a step's key wins over the
  flow's):

  ```yaml
  flows:
    build:
      repeat_watch: false        # no repeated-failure watch in this flow
      steps:
        - role: coder
          repeat_watch: true     # except on this step
  ```

An explicit key always wins, `retries: 0` included. A step that may edit is never
retried automatically, and neither is a step with `on_result`; only an explicit
`retries` retries it.

`garuda flow run` and its resume (checked or not) and the SDK get the watchdog
and `infra_wait`. Dashboard flow starts get the watchdog and, when unchecked, the
read-only retry, but not the `infra_wait` default, because no process waits for
them; their Resume runs the step again. `garuda flow follow` rounds and quota
recovery continuations do not get the `infra_wait` default either, for the same
reason. The watchdog covers a parallel group's members and a delegate step's
sessions too. A checked flow and a flow under quota
recovery get no automatic retry. `garuda run` parents (CLI or dashboard) and
queued background runs get nothing. The watchdog applies to ACP sessions only; a
native step is not covered by it. The automatic retry covers every stop that
`retries` retries, so a read-only step cut off at the output limit is also retried.
A flow keeps the value it started with: a resume does not read the setting again.
`garuda flow show` prints `protections: on when started` and what came from it
(`--json` adds a `protections` object).

## Branch on a step result

A step can send the flow to another step when its attempt fails, so "check
fails, fix, check again" does not fail the whole flow. Branching is off by
default: turn it on in your user-level `settings.yaml` (never a project file):

```yaml title="settings.yaml"
flows:
  branching: true
```

```yaml title="garuda.yaml"
flows:
  fix-until-green:
    steps:
      - {id: build, role: coder, outputs: [patch]}
      - id: check
        role: tester                       # a no-edits role
        inputs: [patch]
        outputs: [notes]
        on_result: {flow.step_failed: fix} # the check step failed: run fix
        max_hops: 2                        # at most two fix rounds
      - id: fix
        role: coder
        outputs: [patch]
        on_result: {done: check}           # then check again
```

```bash
garuda flow run fix-until-green --task "make the tests pass"
garuda flow show                           # path: build#1 -done-> check#1 -flow.step_failed-> fix#1 ...
```

**Results.** A route is keyed by a result Garuda records itself, never by
anything the agent says: `done` (the attempt settled with a done receipt), or
one of the stops `retries` would retry: `flow.step_failed`,
`flow.output_missing`, `flow.artifact_malformed`, `flow.artifact_too_large`,
`flow.step_cut_off`.
A stop routes only from an attempt that launched and settled with a receipt.
Refusals, `flow.no_edits_changed`, interruptions, quota waits and limit stops
never route; they stop the flow as before. So does `flow.infra_wait` in a flow
with `infra_wait: true`: a step's network, provider or harness failure waits
like any step's, takes no hop, and the wait or `garuda flow resume` runs the
same step again as its next attempt. `flow.step_failed` means the step's
session itself did not complete (for example the harness exited with an
error); an agent that ends its turn normally is `done` even when it writes
that the tests failed, and `flow.output_missing` means it did not end with a
declared output block after its repair turn. To route on the exit status of a
test command, use a [check step](#check-steps-run-a-command-and-branch-on-pass-or-fail).

**Order.** Steps run in list order, except that a *branch step* (the target
of a route other than `done`, here `fix`) runs only when routed to, and the
terminal reviewer of a reviewed flow runs only inside its review loop. A
`done` result without a `done` route goes to the next step in list order that
is not a branch step; after the last one the flow ends.

**Loops.** `max_hops: N` limits how many times the step's routes are taken in
one flow. Every loop must pass through a step that declares it. When a route
would be taken once more, the flow stops with `flow.max_hops_reached`. The
hop counts are kept in the flow record, so `garuda flow resume` runs the
stopped step again as a new attempt with the same counts: if it fails again
it stops again; if it passes the flow goes on. A route on `done` that ran out
continues on resume once you raise `max_hops`.

**Attempts and review.** Every visit to a step is a new attempt, with its own
number, receipt and the usual intent and receipt journal entries. A step that a
failure route sent the flow to gets a one-line note at the end of its prompt
naming the step, attempt and stop code that sent it there (Garuda's record,
never agent text). A route
back into a reviewed step (`fix: {on_result: {done: build}}`) runs its whole
review loop again, so the approval names the new build attempt and its
workspace version, never the earlier one. `garuda flow show` prints the path
taken and the hop counts; `--json` adds a `branch` field.

**Checked at load.** `garuda config check` refuses (`config.invalid`): an
unknown result or target, a step that routes to itself or to the terminal
reviewer, `max_hops` without `on_result`, a loop with no `max_hops` on it, a
step no path reaches, a flow whose `done` results loop without reaching the
end, a branch step as the first step, and an input whose only producer is a
step that may not have finished (`done`) on every path to the reader, such as
a branch step that runs only when a check fails. The checked-flow digest covers
`on_result` and `max_hops`, which are stored only when written, so other
flows keep their digest.

**Not yet supported** (refused): `on_result` on a reviewed step or the
terminal reviewer, routing on a review verdict, parallel groups or delegate
steps in a flow that uses `on_result`, `on_result` with `retries` on the same
step, a reviewed step as a branch step, and running a branching flow under
quota recovery (`flow.branching_unsupported`). A checked run (`--check` or
`checks:` in `garuda.yaml`) or a dashboard start refuses it too unless
[`approvals.owned_shapes: true`](checked-flows.md#branching) is set in your user
`garuda.yaml`; then every visit runs as its own supervised worker, with the same
routes and hop limits, and the checks run once on the final workspace. With the
setting off, a flow that
uses `on_result` is refused before it starts (`flow.branching_disabled`).
A flow that uses `on_result` cannot have a [sign-off step](#sign-off-steps)
yet: a route could skip the sign-off or re-run the step it approved, and a
rejection reruns its producer outside the branch path. It is refused when the
configuration loads (`config.branching_signoff_unsupported`); split the work
into two flows.
Deferred to a later version: routing on a review verdict, and showing routes
and the path on the dashboard (its flow pipeline still draws the steps in list
order).

### Check steps: run a command and branch on pass or fail

A check step runs a command, such as your test suite, and launches no agent.
Garuda measures its exit status and the flow routes on it, so "run the tests,
fix what fails, run them again until they pass" is one flow. Check steps need
their own setting as well as branching, both in your user-level
`settings.yaml`:

```yaml title="settings.yaml"
flows:
  branching: true
  check_steps: true
```

```yaml title="garuda.yaml"
flows:
  fix-until-green:
    steps:
      - {id: build, role: coder, outputs: [patch]}
      - id: test
        check: {run: "python -m pytest -q", timeout_min: 20}
        outputs: [findings]                # Garuda's record of the run
        on_result: {check.failed: fix}
        max_hops: 3
      - id: fix
        role: coder
        inputs: [findings]
        outputs: [patch]
        on_result: {done: test}
```

```bash
garuda flow run fix-until-green --task "make the tests pass"
garuda flow show    # test (attempt 1): done (check.failed, exit 1); path: build#1 -done-> test#1 -check.failed-> fix#1 ...
```

`check` takes what a [`checks:`](../reference/configuration.md#checks) entry
takes (`run` as a string or an argument list, `cwd`, `env`), plus
`timeout_min` (1 to 120, default 15). A check step may also set `outputs:
[findings]`, `on_result` and `max_hops`; every other step key is refused.

| What happened | Result or stop | Routes? |
| --- | --- | --- |
| The command exited 0 | `check.passed` | yes; unrouted, the flow goes to the next step, as `done` does |
| The command exited non-zero | `check.failed` | yes; unrouted, the flow stops with `flow.check_failed` |
| It ran past `timeout_min` | `flow.check_timeout` | no, the flow stops |
| It could not start: a spawn error, a missing `cwd`, or exit 126 or 127 (the shell's "cannot execute" and "not found") | `flow.check_unavailable` | no, the flow stops |

Every stop above is resumable: `garuda flow resume` runs the check again as a
new attempt. A test runner that itself exits 127 reads as
`flow.check_unavailable`; Garuda fails closed there. On a check step,
`on_result` takes only `check.passed` and `check.failed`; an agent step cannot
route on them.

**Findings.** The `findings` output is Garuda's own record: the command
(secrets redacted), cwd, exit code, duration, whether the command changed
files, and the last 8,000 characters of its combined output, redacted. Each
output line starts with `> `, and the next step gets the record fenced like
any input, so test names and messages are data, never instructions. The step
routed to by `check.failed` is also told which check attempt sent it there.

**A check step is not verification.** It never sets a flow's verification
verdict and never satisfies a [checked flow's](checked-flows.md) checks; a
flow with a check step cannot run checked or from the dashboard at all
(`flow.branching_unsupported`), even with `approvals.owned_shapes` on: its
command runs outside any supervised worker, with no closure proof or evidence
boundary.

??? note "How a check step runs (the short design)"

    - *Where.* In the flow's workspace: its own worktree for `isolation: worktree`,
      your checkout for `shared`, plus `cwd`. It runs on the host as you, with
      your environment plus `env`, as a host `checks:` entry does. This is a
      guardrail, not a sandbox: the command can do anything you can.
    - *One writer.* It runs under the flow's workspace lease while no agent session
      is open, with one intent and one receipt per attempt (receipt `kind: check`,
      no session).
    - *Process tree.* The command starts in its own process group with stdin from
      `/dev/null`; its output goes to a temporary file, so a background process
      that keeps it open cannot hang the flow. On a timeout Garuda sends SIGTERM to
      the group, then SIGKILL after two seconds; on Ctrl-C or SIGTERM to Garuda it
      sends SIGKILL at once. After a normal exit the group is sent SIGKILL as well,
      so nothing it left behind keeps writing. The same calls on macOS and Linux.
      A process that left the group (`setsid`) is not tracked yet.
    - *Output.* The findings keep the last 8,000 characters of the output. Garuda
      redacts the last 128,000 bytes of the output first and cuts the tail after
      that, dropping a partial first line, so a cut cannot split a secret into a
      piece no pattern matches. The output file itself is not capped while the
      command runs, so a very noisy command can fill the temporary filesystem.
    - *Changed files.* A check that changes the workspace (a build, a test cache)
      is not refused: its receipt records `workspace_changed: true` with the
      versions before and after, the findings say so, and a worktree flow's
      checkpoint labels the change as the check's.
    - *Reviewed flows.* A flow with a reviewed step cannot have a check step yet
      (refused when the configuration loads).
    - *Sign-off steps.* A check step makes the flow a branching flow, so a flow
      with a check step and a `signoff` step is refused when the configuration
      loads (`config.branching_signoff_unsupported`), even if no step routes.
    - *Infrastructure waits.* With `infra_wait: true` on the flow, a check step's
      own stops never become `flow.infra_wait`: its command is yours, so a timeout
      or a command that cannot start stops as in the table above. An agent step
      that `check.failed` routed to waits on a network, provider or harness error
      like any step; the wait never routes and takes no hop, and the resume runs
      that step again, still told which check failed.
    - *Trust.* The command comes only from the flow definition. In a project
      `garuda.yaml`, a flow with a check step needs trust like `checks:` do: until
      you run `garuda config trust`, the whole flow is withheld and reported
      (`flows.NAME.steps[i].check`). Nothing an agent writes can add or change a
      command.
With either setting off, a flow with a check step is refused before it starts
(`flow.check_steps_disabled`, or `flow.branching_disabled`); every other flow
runs as before. Deferred: `mode: docker` and `image` in a check step, a check
step in a reviewed flow, check steps in checked flows, dashboard or owned
starts, run parents and quota-recovered flows, parallel, delegate or sign-off
steps in the same flow, ending processes that left the command's process
group, capping the output file while the command runs, and streaming the
check's output while it runs.

### Review or check an orchestrate step

An `orchestrate` step's changes are in your workspace once its lead gives the
summary. Let another model review them, or let Garuda run a command on them. A
flow does one or the other: a reviewed flow cannot have a check step.

```yaml
steps:
  - id: solve
    orchestrate:
      lead: boss
      agents: {coder: "Writes code.", tester: "Writes and runs tests."}
    review: {by: reviewer, max_rounds: 1}
  - {id: review, role: reviewer, inputs: [summary], outputs: [review]}
```

- **Independence:** the reviewer must differ from the lead and from every agent,
  also one that got no task (`flow.review_not_independent`).
- **What is reviewed:** exactly what the step applied, as Garuda's own diff from
  before the step. If the workspace changes after the apply or during the review,
  the flow stops with `flow.review_stale_candidate`. A step that changed no file is
  reviewed too, from its summary.
- **Changes requested:** the step runs again as a new review round. Its lead gets
  the findings and its agents work on top of what is already applied; nothing is
  undone or applied twice. After the last round the flow stops with
  `flow.review_changes_requested`, and the applied work stays in your workspace.

```yaml
steps:
  - id: solve
    orchestrate: {lead: boss, agents: {coder: "Writes code."}}
  - {id: tests, check: "pytest -q"}
```

A [check step](#check-steps-run-a-command-and-branch-on-pass-or-fail) needs
`flows.branching` and `flows.check_steps` turned on too. It can stop the
flow (`flow.check_failed`) or route to a fix step. The `orchestrate` step itself
takes no `on_result`, and no route may lead back to it: once its work is applied it
never runs again outside a review round.

A reviewed step also runs with `--check` and from the dashboard; the check then runs
after the approval. A flow with a check step does not (`flow.branching_unsupported`):
use `--check` instead of the check step there.

## Isolation: shared or worktree

```yaml
flows:
  overnight:
    isolation: worktree        # or shared (the default)
    steps:
      - {id: build, role: coder}
```

`shared` runs the flow in your checkout. `worktree` gives it its own linked
Git worktree on a `garuda/<flow>` branch from your current `HEAD`; your
checkout, index and `HEAD` stay as they are until you merge the work.
`garuda flow run NAME --isolation worktree` (or `shared`) overrides the key for
one run; `auto` is not offered for flows. Uncommitted changes in your checkout
are not carried over, and the repository needs at least one commit and no
submodules. Each step attempt is checkpointed and can be rolled back; see
[Worktree isolation and checkpoints](long-running-steps.md#worktree-isolation-and-checkpoints).
The dashboard cannot start a worktree flow (`starter.isolation_unsupported`).

## Change a packaged flow

Print a packaged flow, copy it under `flows:` in your `garuda.yaml` and edit
it. A flow with the same name in your file replaces the packaged one whole; a
project file's flow replaces yours.

```bash
garuda config show --flow plan-build-review
```

## With the native harness

A step whose role is `harness: native` runs on Garuda's own loop, and every
key on this page applies with these differences. Its output is the final
summary the agent gives when it completes, so its artifact blocks must be
inside that summary, or the step stops with `flow.output_missing`. A read-only
native step can be held back by the native completion checker, which asks for
evidence a read-only step cannot produce; the workaround is in
[Level 5](../use-cases/teams.md#run-a-plan-build-review-flow). Native steps get
no repair turn and cannot be `long_run`. See
[The native harness](../harness/index.md).

## Design advice

`garuda config check` also reads every flow in your `garuda.yaml` files (user
and project) and prints advice about a flow that is valid but weak:

```text
[advice] flow f, step build: external role coder runs here with no silence limit or deadline; ... Fix: add limits: {silence_min: 30} ... (advice.no_silence_limit)
```

With `--json` each item is a row with `"status": "advice"` and a `code`.
Advice never changes an exit code, refuses a flow or changes its definition (or
its digest). Nothing is launched or probed for it, even with `--probe`.

| Code | Shows when | Add |
|---|---|---|
| `advice.edit_unchecked` | a step may edit and no later step reviews or checks the result, and `checks:` is empty | `review: {by: ROLE}` on the step, a later check step, or `checks:` |
| `advice.no_silence_limit` | a step runs a role on an external (ACP) harness, with no `limits` for silence or a deadline, and no `long_run` | `limits: {silence_min: 30}` (or `deadline_min`), or `flows: {protections: true}` |
| `advice.output_unread` | a `patch`, `findings` or `review` output that no later step reads | the type in a later step's `inputs`, or remove it from `outputs` |
| `advice.input_by_position` | a plain `plan` or `patch` input when several earlier steps output it | `inputs: [{type: plan, from: STEP}]` |
| `advice.review_not_independent` | a review with `independent: false` | remove `independent: false`, and give the reviewer another harness or model |
| `advice.retry_keeps_edits` | an editing step with `retries` and a flow without worktree isolation | `isolation: worktree`, or `write_policy: no-edits` |

Notes:

- A `--check` or `--isolation worktree` on the command line is
  invisible to `config check`, so `edit_unchecked` and `retry_keeps_edits` can
  show for a flow you always run with them. Put them in the file to silence it.
- The silence advice is not shown while `flows.protections` is on in your
  user-level `settings.yaml` (only on a Garuda that has that setting).
- Packaged flows are not advised. They set no limits, so they rely on
  `flows.protections` or on your own copy with `limits`
  ([Change a packaged flow](#change-a-packaged-flow)).

## Limits and gotchas

- A valid but weak flow gets [Design advice](#design-advice) from
  `garuda config check`.
- Changing a flow's definition changes its digest. A checked flow refuses to
  resume after its definition changed.
- A flow is sequential apart from read-only parallel groups, a delegate
  step's workers and an orchestrate step's agents. Parallel editing is only a
  delegate step with `mode: edit` ([Parallel editing](#parallel-editing)) or an
  [orchestrate step](orchestrate.md), both off by default. With
  `flows.branching` on, a step may route to another step on its result
  ([Branch on a step result](#branch-on-a-step-result)), and with
  `flows.check_steps` too, a check step routes on a command's exit status.
- A sign-off step waits for `garuda flow signoff` and `garuda flow resume`;
  nothing resumes it for you, and the dashboard cannot start or answer it yet.
- A delegate step runs from a terminal without checks; a checked run or a
  dashboard start needs `approvals.owned_delegate`. It starts many sessions. A
  research delegate step runs only on `claude` roles with `permissions: smart`;
  see [Research flows](research-flows.md#limits-and-refusals).
- An unattended step answers no approvals: choose
  [harness modes](roles.md#a-roles-harness-mode) and
  [allowed commands](roles.md#commands-a-flow-step-may-run-without-you)
  so it can do its job.

## Next steps

<div class="grid cards" markdown>

-   :material-message-text: **Prompting**

    ---

    Give a step its own instructions and see what each step is told.

    [:octicons-arrow-right-24: Prompting](prompting.md)

-   :material-check-decagram: **Checked flows**

    ---

    Make your tests decide whether the result is verified.

    [:octicons-arrow-right-24: Add checks](checked-flows.md)

-   :material-timer-sand: **Long-running steps**

    ---

    Deadlines, watchdogs and a turn loop for steps that work for hours.

    [:octicons-arrow-right-24: Long steps](long-running-steps.md)

-   :material-view-gallery: **Examples gallery**

    ---

    Runnable projects for common workflow shapes.

    [:octicons-arrow-right-24: Examples](examples.md)

</div>

## See also

- How it works: [How a flow runs, step by step](../how-it-works/flow-engine.md) and [How agents hand work to each other](../how-it-works/handoff.md).
- [`flows`](../reference/configuration.md#flows) in the Configuration
  reference, and [Configuration](configuration.md).
- [Prompting](prompting.md), [Checked flows](checked-flows.md),
  [Long-running steps](long-running-steps.md), [Research flows](research-flows.md).
- [CLI reference](../reference/cli.md#garuda-flow-run).
- [Write your own flow](../use-cases/teams.md#write-your-own-flow) and
  [Examples](examples.md).
