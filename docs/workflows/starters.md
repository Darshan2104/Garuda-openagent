# Starters and ready-made workflows

Run a ready-made flow on your own roles, with no flow to write.

<p class="gd-facts" markdown>Before you start: roles defined with `garuda init`
([Roles](roles.md#set-up-roles-with-garuda-init)) · a Git checkout with at
least one commit</p>

## Pick a flow

Each card names a packaged flow, when to use it, and the command that runs it.
Select a card for the flow's diagram and the roles it needs.

<div class="grid cards" markdown>

-   :material-map-outline: **A plan, nothing changed**

    ---

    Use it to see how a change would be made before anyone edits.

    `garuda flow run plan-only -t "Plan a retry limit for the client"`

    [:octicons-arrow-right-24: plan-only](#plan-only)

-   :material-map-check-outline: **A plan a second model checks**

    ---

    Use it when the plan matters enough for a review of its own.

    `garuda flow run reviewed-plan -t "Plan the move to the new config format"`

    [:octicons-arrow-right-24: reviewed-plan](#reviewed-plan)

-   :material-eye-outline: **Two reviews of the workspace at once**

    ---

    Use it to have two models review the code as it is; a lead merges their findings.

    `garuda flow run dual-review -t "Review the login code for security problems"`

    [:octicons-arrow-right-24: dual-review](#dual-review)

-   :material-magnify: **An answer from the web, with citations**

    ---

    Use it for a question that splits into parts to look up separately.

    `garuda flow run research -t "Compare the three main Python packaging tools"`

    [:octicons-arrow-right-24: research](#research)

-   :material-account-multiple: **A small change, reviewed**

    ---

    Use it for a fix or a small feature that another model should check.

    `garuda flow run pair -t "Fix the off-by-one error in pagination, with a test"`

    [:octicons-arrow-right-24: pair](#pair)

-   :material-rocket-launch: **Plan, build, review**

    ---

    Use it for a change that should be planned first, then reviewed.

    `garuda flow run plan-build-review -t "Add a --version flag"`

    [:octicons-arrow-right-24: plan-build-review](#plan-build-review)

-   :material-binoculars: **Look first, then plan, build, review**

    ---

    Use it in a codebase the agents do not know: a read-only scout goes first.

    `garuda flow run scout-plan-build-review -t "Add a /health endpoint"`

    [:octicons-arrow-right-24: scout-plan-build-review](#scout-plan-build-review)

-   :material-hand-back-right-outline: **Approve the plan yourself**

    ---

    Use it when no code should be written until you sign off on the plan.

    `garuda flow run gated-build -t "Change the export file format"`

    [:octicons-arrow-right-24: gated-build](#gated-build)

-   :material-account-group: **More checking before the final review**

    ---

    Use it for a risky change: QA and a second reviewer check the build before the final review.

    `garuda flow run team-build -t "Rewrite the retry logic, with tests"`

    [:octicons-arrow-right-24: team-build](#team-build)

-   :material-call-split: **Several coders at once**

    ---

    Use it for speed, when the work splits into parts that touch separate files.

    `garuda flow run split-build-review -t "Add a --json flag to export, with tests and docs"`

    [:octicons-arrow-right-24: split-build-review](#split-build-review)

-   :material-account-network: **A lead that decides as it goes**

    ---

    Use it when you cannot plan the parts ahead: a lead hands out tasks, reads the results and calls agents back.

    `garuda flow run orchestrate -t "Add rate limiting to the API, with tests and docs"`

    [:octicons-arrow-right-24: orchestrate](#orchestrate)

</div>

`garuda flow list` shows which of these are ready on your roles and what each
still needs. [Which flow should I pick?](#which-flow-should-i-pick) compares
their set-up.

## What ships with Garuda

You do not have to write a flow to use one. Garuda ships eleven **packaged
flows** that run on the roles you define, and five **starters**: guided
journeys (plan a change, build and review, ask a specialist…) that take
structured fields, show a preview with readiness and the equivalent command,
and run a packaged flow or a single role run for you.

Use them to get a real result before you design your own flow, or to give
people a fixed, previewable way to start common work.

## Quick example

```bash
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
garuda init
garuda starter list
garuda starter run plan-change --goal "Add reconnect status" --source client.py --preview
garuda starter run plan-change --goal "Add reconnect status" --source client.py
```

## Packaged flows

Eleven flows ship with Garuda. They run by name on the roles you define in
`garuda.yaml`. You do not copy them into your file to use them.

```bash
garuda flow list                               # every flow, its roles, and what is missing
garuda config show --flow plan-build-review    # print one flow to read or copy
garuda flow run plan-build-review -t "Add a --version flag"
```

A flow of the same name in your `garuda.yaml` replaces the packaged one.
Running a flow whose roles are missing refuses and lists them.

### Which flow should I pick?

| You want | Pick | Edits code? | Set-up beyond `garuda init` |
|---|---|---|---|
| A plan, fast, with nothing changed | [`plan-only`](#plan-only) | No | None |
| A plan that a second model checks | [`reviewed-plan`](#reviewed-plan) | No | None |
| Two models to review the workspace at once | [`dual-review`](#dual-review) | No | `second-reviewer` and `lead` roles |
| An answer from the web, with citations | [`research`](#research) | No | `lead`, `researcher` and `citer` roles |
| A small change, reviewed by another model | [`pair`](#pair) | Yes | None |
| A change that is planned first, then reviewed | [`plan-build-review`](#plan-build-review) | Yes | None |
| The same, with a read-only look at the code before the plan | [`scout-plan-build-review`](#scout-plan-build-review) | Yes | None |
| To approve the plan yourself before any code is written | [`gated-build`](#gated-build) | Yes | `approvals.signoff_steps: true` |
| More checking: QA and a second reviewer before the final review | [`team-build`](#team-build) | Yes | `qa` and `second-reviewer` roles |
| Speed: several coders on parts that touch separate files | [`split-build-review`](#split-build-review) | Yes | `lead` role and `approvals.parallel_edits: true` |
| A lead that decides who does what, turn by turn | [`orchestrate`](#orchestrate) | Yes | `lead` role and `flows.orchestrate: true` in `settings.yaml` |

`garuda init` proposes the roles `scout`, `planner`, `coder` and `reviewer`.
`garuda init --flows NAME[,NAME...]` (or `--flows all`) also proposes every
other role the flows you name need, turns on their opt-in settings in
`garuda.yaml` (not `flows.orchestrate`, which you set yourself in
`settings.yaml`), and puts
each reviewer on another harness or model than the roles it reviews where what
is installed allows it; see
[Roles and opt-in settings for packaged flows](roles.md#roles-and-opt-in-settings-for-packaged-flows).

### How to read the diagrams

Each diagram below is drawn from the flow's definition in
[`garuda/flows/packaged.py`](https://github.com/Darshan2104/Garuda-openagent/blob/main/garuda/flows/packaged.py).
A test checks that every step and role in that file appears here.

- A box says **step id · role**. *read-only* marks a `write_policy: no-edits`
  step: it may not change files.
- The words on an arrow are the artifacts that step hands on (`plan`,
  `patch`, `review`, `findings`, `notes`, `summary`). "+ plan" means the step
  also gets an artifact from an earlier step.
- A frame around several boxes is one step: a parallel group, or a delegate or
  orchestrate step with its lead and workers or agents.
- A six-sided box is a sign-off: the flow stops and waits for you.
- An arrow back to an earlier step is a review loop. `max_rounds` is how many
  times that step may run again: `max_rounds: 2` allows three rounds in all.

Read-only steps on an external harness (Claude Code, Codex and others) run in
Docker confinement, so they need a
[confinement image](roles.md#read-only-roles-run-in-docker). Without one, copy
the flow into your `garuda.yaml` and adjust it, as
[Your first flow](first-flow.md) does.

### `plan-only`

A read-only look at the task, then a plan. Nothing is changed. The
`plan-change` and `plan-feedback` starters run this flow.

```mermaid
flowchart LR
  task(["Your task"]) --> scout["scout · scout<br/>read-only"]
  scout -->|notes| plan["plan · planner<br/>read-only"]
  plan -->|plan| result(["A plan.<br/>No file changed"])
```

- **Roles:** `scout`, `planner`
- **Edits code:** no
- **Opt-in setting:** none
- **Run:** `garuda flow run plan-only -t "Plan reconnect status for client.py"`

### `reviewed-plan`

A read-only look, a plan, and an independent reviewer who checks the plan.
If the reviewer asks for changes, the planner writes the plan again with the
findings. Nothing is changed.

```mermaid
flowchart LR
  task(["Your task"]) --> scout["scout · scout<br/>read-only"]
  scout -->|notes| plan["plan · planner<br/>read-only"]
  plan -->|"plan (+ notes)"| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 2, up to 3 rounds"| plan
  review -->|"review: approved"| result(["A reviewed plan.<br/>No file changed"])
```

- **Roles:** `scout`, `planner`, `reviewer`
- **Edits code:** no
- **Opt-in setting:** none
- **Run:** `garuda flow run reviewed-plan -t "Plan the move to async I/O"`

### `dual-review`

Two reviewers read one snapshot of your workspace at the same time. A `lead`
merges their findings into one summary. Nothing is changed.

```mermaid
flowchart LR
  task(["Your task:<br/>what to review"]) --> reviews
  subgraph reviews ["reviews · parallel group, one snapshot, read-only"]
    direction TB
    r1["reviewer"]
    r2["second-reviewer"]
  end
  reviews -->|"findings, one per reviewer"| merge["merge · lead<br/>read-only"]
  merge -->|summary| result(["Merged findings.<br/>No file changed"])
```

- **Roles:** `reviewer`, `second-reviewer`, `lead`
- **Edits code:** no
- **Opt-in setting:** none
- **Run:** `garuda flow run dual-review -t "Review the uncommitted retry changes in client.py"`
- **Runs from:** a terminal. A checked run (`--check`, Linux) and a dashboard
  start also need `approvals.owned_shapes: true`
  ([Parallel groups](checked-flows.md#parallel-groups)); without it a checked
  run refuses the group (`flow.parallel_verification_unavailable`) and so does
  a dashboard start.

The reviewers get only your task, so say there what to review. They see the
workspace as it is, uncommitted changes included. See
[Roles for the parallel flows](#roles-for-the-parallel-flows).

Each reviewer starts its findings with a requirements ledger. Garuda combines
the two into one table: each requirement, both reviewers' statuses and text,
and the strictest status (`unmet` over `unverified` over `met`). `garuda flow
show` prints it, and the `lead` receives it as a fact beside the findings.
`dual-review` has no plan, so each reviewer numbers the requirements itself and
the same id may name different requirements; the table says so. For shared
ids, and for `requirements_gate`, which stops the flow on an unmet
requirement, use a flow with a plan step before the group. See
[Combined requirements](defining-flows.md#combined-requirements).

### `research`

One [delegate step](research-flows.md) in research mode. A `lead` splits your
question into tasks, `researcher` sessions search the web at the same time,
and the lead either starts another round or writes a summary. A `citer` then
adds citations from the notes to the summary.

```mermaid
flowchart TD
  task(["Your question"]) --> lead
  subgraph research ["research · delegate step, on the host under a guardrail"]
    direction TB
    lead["lead<br/>writes 1 to 4 tasks a round"] -->|tasks| workers["researcher × up to 4 at once<br/>max_workers: 4<br/>web search and public pages only"]
    workers -->|notes| lead
    lead -->|"summary, after at most<br/>max_rounds: 2 worker rounds"| citer["citer<br/>adds citations from the notes"]
  end
  citer -->|"notes, summary"| result(["A cited answer.<br/>No file changed"])
```

- **Roles:** `lead`, `researcher`, `citer`, each a `claude` role with
  `permissions: smart` ([example](examples.md#research-flow))
- **Edits code:** no. This is kept by a guardrail, not confinement: every
  session runs on the host in an empty scratch folder, requests are denied
  except a researcher's public web fetches, and your workspace is checked
  afterwards. It needs no confinement image.
- **Opt-in setting:** none
- **Run:** `garuda flow run research -t "Compare EU and US rules on AI model disclosure"`
- **Runs from a terminal, or from the dashboard with a setting:** a checked run (`--check`, Linux) needs
  `approvals.owned_delegate: true` in your user `~/.agent/garuda.yaml`, which
  runs every session as a supervised worker
  ([Checked flows](checked-flows.md#delegate-steps-in-a-checked-flow)); without
  it a checked run refuses (`flow.delegate_verification_unavailable`). The
  same setting lets a dashboard start run it
  ([Flows in the dashboard](../guides/web-dashboard.md#flows)); without it a
  dashboard start refuses it too.

How a round works, the guardrail and the cost are in
[Research flows](research-flows.md).

### `pair`

A coder makes the change and an independent reviewer reviews it. If the
reviewer asks for changes, the coder runs again with the findings.

```mermaid
flowchart LR
  task(["Your task"]) --> build["build · coder<br/>edits the workspace"]
  build -->|patch| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 2, up to 3 rounds"| build
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `coder`, `reviewer` (on a different harness or model from the coder)
- **Edits code:** yes (the coder)
- **Opt-in setting:** none
- **Run:** `garuda flow run pair -t "Fix the flaky test in tests/test_cache.py"`

### `plan-build-review`

A plan, an implementation, and an independent review. The reviewer gets both
the plan and the patch, so it checks the change against the plan. The
`build-review` starter runs this flow.

```mermaid
flowchart TD
  task(["Your task"]) --> plan["plan · planner<br/>read-only"]
  plan -->|plan| build["build · coder<br/>edits the workspace"]
  build -->|"patch (+ plan)"| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 2, up to 3 rounds"| build
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `planner`, `coder`, `reviewer`
- **Edits code:** yes (the coder)
- **Opt-in setting:** none
- **Run:** `garuda flow run plan-build-review -t "Add a --version flag" --check "python -m pytest -q"`

### `scout-plan-build-review`

`plan-build-review` with a read-only look at the code first, so the planner
starts from the scout's notes.

```mermaid
flowchart TD
  task(["Your task"]) --> scout["scout · scout<br/>read-only"]
  scout -->|notes| plan["plan · planner<br/>read-only"]
  plan -->|plan| build["build · coder<br/>edits the workspace"]
  build -->|"patch (+ plan)"| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 2, up to 3 rounds"| build
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `scout`, `planner`, `coder`, `reviewer`
- **Edits code:** yes (the coder)
- **Opt-in setting:** none
- **Run:** `garuda flow run scout-plan-build-review -t "Add retries to the HTTP client"`

### `gated-build`

`plan-build-review` with a [sign-off step](defining-flows.md#sign-off-steps)
after the plan: the flow stops and waits for you before the build spends any
quota.

```mermaid
flowchart TD
  task(["Your task"]) --> plan["plan · planner<br/>read-only"]
  plan -->|plan| approve{{"approve · you sign off on the plan<br/>timeout_min: 1440 (24 hours)"}}
  approve -->|"reject with a note<br/>max_rounds: 2 notes"| plan
  approve -->|"approved plan"| build["build · coder<br/>edits the workspace"]
  build -->|"patch (+ plan)"| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 2, up to 3 rounds"| build
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `planner`, `coder`, `reviewer`
- **Edits code:** yes (the coder)
- **Opt-in setting:** `approvals.signoff_steps: true` in your user
  `~/.agent/garuda.yaml`
- **Run:** `garuda flow run gated-build -t "Add a --version flag"`, then
  answer with `garuda flow signoff` and continue with `garuda flow resume`
- **Runs from a terminal only:** a dashboard start refuses a flow with a
  sign-off step (`flow.signoff_unsupported`). A checked run (`--check`)
  waits at the sign-off like any resumable stop.

```yaml
approvals:
  signoff_steps: true
```

```bash
garuda flow run gated-build -t "Add a --version flag"
garuda flow signoff latest                    # shows the plan and the answer commands
garuda flow signoff latest --approve --digest SHA256
garuda flow resume latest                     # build and review run
```

To ask for another plan, run `garuda flow signoff latest --reject --note "..."`
and then `garuda flow resume latest`: the planner runs again with your note,
and the new plan waits for a new answer (up to two notes). With no answer
within 24 hours, the next `flow resume` stops the flow with
`flow.signoff_expired`; it never approves by itself. The sign-off is not a
review: the reviewer still reviews the build.

While the setting is off, `garuda flow list` marks the flow
`needs approvals.signoff_steps: true (off)`, and `garuda flow run gated-build`
refuses before any session starts (`flow.signoff_disabled`). Plain `garuda init`
does not copy this flow into the file it proposes; `garuda init --flows gated-build`
turns the setting on, with a comment, and does.

### `team-build`

A plan and an implementation, then QA and a second reviewer check the build
at the same time. The coder fixes their findings, and the final reviewer
reviews the fix once.

```mermaid
flowchart TD
  task(["Your task"]) --> plan["plan · planner<br/>read-only"]
  plan -->|plan| build["build · coder<br/>edits the workspace"]
  build -->|"patch (+ plan)"| audit
  subgraph audit ["audit · parallel group, one snapshot, read-only"]
    direction LR
    qa["qa"]
    r2["second-reviewer"]
  end
  audit -->|"findings (+ plan, patch)"| fix["fix · coder<br/>edits the workspace"]
  fix -->|"patch from fix (+ plan)"| review["review · reviewer<br/>read-only"]
  review -->|"review: approved"| result(["A reviewed change"])
  review -->|"changes requested<br/>max_rounds: 0, no second fix"| stop(["Flow stops:<br/>flow.review_changes_requested"])
```

- **Roles:** `planner`, `coder`, `qa`, `second-reviewer`, `reviewer`
- **Edits code:** yes (the coder, in `build` and `fix`)
- **Opt-in setting:** none
- **Run:** `garuda flow run team-build -t "Add rate limiting to the API client"`
- **Runs from:** a terminal. A checked run (`--check`, Linux) and a dashboard
  start also need `approvals.owned_shapes: true`
  ([Parallel groups](checked-flows.md#parallel-groups)); without it a checked
  run refuses the group (`flow.parallel_verification_unavailable`) and so does
  a dashboard start.

The final review has no fix round (`max_rounds: 0`). A second fix would have
to read the QA and second-review findings after the first fix changed the
workspace, and Garuda never hands a step findings about an earlier version of
the workspace (`flow.input_stale`). If the reviewer asks for changes, the flow
stops with `flow.review_changes_requested`.

The final reviewer's diff covers the `fix` step only: a read-only step cannot
read the earlier `build` patch once the workspace has moved on. The build
itself is reviewed by `qa` and `second-reviewer`.

Garuda combines the requirements ledgers of `qa` and `second-reviewer` into
one table (see [Combined requirements](defining-flows.md#combined-requirements)),
which `garuda flow show` prints and the `fix` step receives as a fact. The
`audit` group reads the plan, so both use the plan's requirement ids. The
`audit` group cannot take `requirements_gate`: it reviews the build's patch,
which a resumed group would refuse as stale once you change the workspace.

### `split-build-review`

One task, several coders at once. A `lead` splits the task into parts, and
each part lists the files or folders it may change. Up to three `coder`
sessions each work on one part, at the same time, in their own copy of your
workspace. Garuda then writes all their changes into your workspace together,
and `reviewer` reviews the combined change.

```mermaid
flowchart TD
  task(["Your task"]) --> split
  subgraph build ["build · delegate step, mode: edit"]
    direction TB
    split["lead<br/>splits the task into parts<br/>with separate paths"] -->|tasks| coders["coder × up to 3 at once<br/>max_workers: 3<br/>each edits its own copy"]
    coders -->|notes| sum["lead<br/>writes the summary"]
    sum --> combine[["Garuda combines every<br/>change into your workspace<br/>all or nothing"]]
  end
  combine -->|patch| review["review · reviewer<br/>read-only"]
  review -->|"changes requested: findings<br/>max_rounds: 1, up to 2 rounds<br/>the whole step runs again"| build
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `lead`, `coder`, `reviewer`. The lead and the coder must be
  external harness roles that are not read-only. The reviewer must be
  independent of both (`flow.review_not_independent`).
- **Edits code:** yes (the coders; Garuda applies their changes)
- **Opt-in setting:** `approvals.parallel_edits: true` in your user
  `~/.agent/garuda.yaml`
- **Run:** `garuda flow run split-build-review -t "Add a --json flag to export, with tests and docs"`
- **Runs from:** a terminal. A checked run (`--check`, Linux) and a dashboard
  start (with or without checks) also need `approvals.owned_delegate: true`,
  which runs every lead and coder session as a supervised worker and records
  the evidence after the combine
  ([Checked flows](checked-flows.md#delegate-steps-in-a-checked-flow),
  [Flows in the dashboard](../guides/web-dashboard.md#flows)); without it they
  refuse (`flow.delegate_verification_unavailable`).

Use it when a task splits into parts that touch separate files, such as an API
change, its web page and its docs. Prefer `plan-build-review` when the change
is small or its parts touch the same files: one coder works through it, and
a fix round is much cheaper. Prefer `team-build` when you want
more checking (QA and a second reviewer) rather than more speed.

The parts must touch separate paths. No two parts may share a file or folder.
A coder that changes a file outside its part fails, and then nothing is
applied. Every coder is a separate agent session, and so is each of the lead's
two turns, so a run costs more than one coder doing the whole task: one round
of the build step can start up to seven sessions.

```yaml
approvals:
  parallel_edits: true
roles:
  lead: {harness: claude, model_id: opus, permissions: smart}
  coder: {harness: claude, model_id: sonnet, permissions: smart}
  reviewer: {harness: codex, model_id: MODEL_ID, write_policy: no-edits}
```

The review loop works as in `pair`, with one fix round instead of two. When
the reviewer asks for changes, the lead plans again with the findings and the
workspace as it now is, new coders edit their own copies, and Garuda applies
their work on top of the first round's. The reviewer then reviews every change
from both rounds. A round reruns the lead and every coder, so the flow runs
at most 14 sessions for the build and 2 for the reviewer. If the reviewer
still asks for changes after the second round, the flow stops with
`flow.review_changes_requested`. Both rounds' changes stay in your workspace.
Start a new flow to go on: a resume refuses (`flow.review_unresolved`).

The reviewer must be independent of the lead and the coder: a different
harness or model from both, from their fallbacks and from any role they
consult. Otherwise the flow stops before any session with
`flow.review_not_independent`, for example
`role "reviewer" would run as claude · opus, the same identity role "lead"
runs, falls back to or consults`. Give the reviewer, the lead or the coder
another model. To run every role on one harness and model anyway, copy the
flow into your `garuda.yaml` (`garuda config show --flow split-build-review`)
and set `review: {by: reviewer, max_rounds: 1, independent: false}` on the
`build` step; the flow is then labelled as not independent.

While the setting is off, `garuda flow list` marks the flow
`needs approvals.parallel_edits: true (off)`, and
`garuda flow run split-build-review` refuses before any session starts
(`flow.parallel_edits_disabled`). Plain `garuda init` does not copy this flow into
the file it proposes; `garuda init --flows split-build-review` turns the setting
on, proposes a `lead`, and places the reviewer apart from the lead and the coder.
See [Parallel editing](defining-flows.md#parallel-editing)
and
[Review rounds on a parallel editing step](defining-flows.md#review-rounds-on-a-parallel-editing-step)
for the details.

### `orchestrate`

A `lead` decides turn by turn who does what. It gives tasks to three agents, a
`coder`, a `tester` and a `writer`, reads what they return and gives more tasks
until the work is done. Each task runs in its own copy of your workspace.
Garuda then writes every accepted change into your workspace together, and
`reviewer` reviews the result.

```mermaid
flowchart TD
  task(["Your task"]) --> solve
  subgraph solve ["solve · orchestrate step"]
    direction TB
    lead["lead<br/>hands out tasks,<br/>reads the results"] -->|"tasks, max_rounds: 3"| agents["coder, tester, writer<br/>max_parallel: 3 tasks at once<br/>each task edits its own copy"]
    agents -->|"notes and changes"| lead
    lead -->|summary| apply[["Garuda applies every<br/>accepted change once"]]
  end
  solve -->|summary| review["review · reviewer<br/>read-only"]
  review -->|"changes requested<br/>max_rounds: 1,<br/>up to 2 rounds"| solve
  review -->|"review: approved"| result(["A reviewed change"])
```

- **Roles:** `lead`, `coder`, `reviewer`. All three agents run on the `coder`
  role. The reviewer must run on another harness or model than the lead and the
  coder (`flow.review_not_independent`).
- **Edits code:** yes (the agents; Garuda applies their changes)
- **Opt-in setting:** `flows.orchestrate: true`, in your user
  `~/.agent/settings.yaml` (not in `garuda.yaml`)
- **Run:** `garuda flow run orchestrate -t "Add rate limiting to the API, with tests and docs"`
- **Runs from:** a terminal, with or without `--check` (Linux), and the dashboard.
  There, a lead or coder that is read-only on an external harness needs a Docker
  confinement image (`flow.orchestrate_unsupported` otherwise).

```yaml
# ~/.agent/settings.yaml
flows:
  orchestrate: true
```

```bash
garuda init --flows orchestrate --model claude=sonnet --model claude=opus
garuda flow run orchestrate -t "Add rate limiting to the API, with tests and docs"
```

Turn the switch on before you run `garuda init`. On Claude Code without a Docker
image, init also writes a copy of the flow whose reviewer needs no Docker, and it
can do that only with the switch on. If you turn the switch off later, remove that
copy from `garuda.yaml`, or the file is refused (`config.orchestrate_disabled`).
To let the agents run your tests, allow the command in the `coder` role
([Quick start](orchestrate.md#quick-start)).

Prefer `split-build-review` when one round of separate parts is enough: it costs
less. Pick `orchestrate` when later work depends on what the first agents find,
or when an agent may have to be called back. The step can use up to 17 sessions,
and up to 17 more if the reviewer asks for changes.

While the switch is off, `garuda flow list` marks the flow
`needs flows.orchestrate: true in settings.yaml (off)`, and
`garuda flow run orchestrate` refuses before any session starts
(`flow.orchestrate_disabled`). Every other flow works as before. To choose your own
agents and harnesses, see
[Dynamic workflows](orchestrate.md#write-your-own-team) or the tutorial
[Build a dynamic workflow](../use-cases/dynamic-workflow.md).

### Roles for the parallel flows

`dual-review` and `team-build` use `second-reviewer`, `team-build` uses `qa`,
and `dual-review` ends with a `lead`. Plain `garuda init` does not propose these
roles (`garuda init --flows dual-review,team-build` does), and `garuda flow list` shows them as undefined until you add them, for
example:

```yaml
roles:
  reviewer:        {harness: claude, model_id: opus, permissions: readonly}
  second-reviewer: {harness: codex, model_id: MODEL_ID, permissions: readonly}
  qa:              {harness: claude, model_id: sonnet, permissions: readonly}
  lead:            {harness: claude, model_id: opus, permissions: smart}
```

The members of a [parallel group](defining-flows.md#parallel-groups) read one
snapshot of the workspace at the same time. On an external harness every
member must be a `permissions: readonly` role, which runs in Docker
confinement, so it needs a
[confinement image](roles.md#read-only-roles-run-in-docker)
(`flow.parallel_reviewer_not_readonly` otherwise). In `dual-review` that
includes `reviewer`. The `lead` step is `no-edits` and needs the image too.
Each reviewer's findings reach the next step as fenced text, and Garuda adds
the [combined requirements table](defining-flows.md#combined-requirements) it
built from their ledgers as a fact.

## The starters

| Starter | Runs | Changes files? |
|---|---|---|
| `ask-role` | One no-edits role run (default role: `reviewer`) | No |
| `plan-change` | The `plan-only` flow: scout → planner | No |
| `plan-feedback` | The `plan-only` flow, from feedback | No |
| `build-review` | `plan-build-review` (or `pair` with a selected plan) | Yes |
| `run-with-role` | One role run (default role: `coder`), optionally checked | Yes |

A sixth starter, `run-flow`, runs any flow `garuda flow list` shows. It is not
listed by `garuda starter list`; you reach it by its id.

## Use a starter

```bash
garuda starter list
garuda starter show build-review
garuda starter run build-review --goal "Add reconnect status" --requirements "Cover all status transitions" --exclude "Transport rewrite" --constraints "Preserve retry behavior" --source client.py --preview
garuda starter result FLOW_ID --json
```

- `starter list` shows each starter and whether your configuration is ready
  for it. `starter show ID` lists the fields it takes.
- `starter run ID --preview` shows the effective roles and permissions,
  readiness and remedies, source digests, review policy and the exact
  equivalent `garuda flow run` or `garuda run` command, and starts nothing.
  Run it again without `--preview` to start.
- `starter result ID` reads the result: for a flow, the validated artifacts;
  for a run, its stored summary. Missing evidence stays unknown.

| Field | Used by |
|---|---|
| `--goal` | `build-review`, `plan-change`, `run-with-role` (required) |
| `--requirements`, `--exclude`, `--constraints` | Most starters |
| `--feedback`, `--current`, `--desired` | `plan-feedback` |
| `--question` | `ask-role` (required) |
| `--source PATH` | Files or `session:NAME` sources, hashed into the request |
| `--role` | `ask-role`, `run-with-role` |
| `--variant pair --plan-artifact FLOW:STEP:ATTEMPT` | `build-review` from an earlier validated plan; `plan-feedback` takes it without `--variant` |
| `--flow` | `run-flow` |
| `--name`, `--bg`, `--isolation`, `--check` | `run-with-role`; `ask-role` takes only `--name`, and `run-flow` only `--check` |

The flow starters (`plan-change`, `plan-feedback`, `build-review`) take no
execution options: `--check`, `--name`, `--bg` and `--isolation` refuse with
`starter.input_invalid`. For checks or a worktree, run the equivalent command
yourself, for example
`garuda flow run plan-build-review --isolation worktree --check "python -m pytest" --task "Add reconnect status"`.
If trusted checks are configured, `build-review` selects them itself.

## From a plan to a build

A plan never starts an implementation by itself. To build from a validated
plan, name it by its `FLOW:STEP:ATTEMPT` reference:

```bash
garuda starter run build-review --variant pair --plan-artifact FLOW_ID:plan:1
```

The full plan, with its recorded goal, requirements, exclusions and
constraints, reaches the coder. Missing, changed or ambiguous evidence
refuses; a brief never stands in for the plan.

## Run your own flow as a starter

```bash
garuda starter run run-flow --flow plan-only --goal "Add reconnect status" --source client.py --preview
```

`--flow` takes any flow `garuda flow list` shows, including one defined by a
project's `garuda.yaml`. The preview names the defining file and whether it
is trusted (`flow.project_source`), and `--preview --json` adds a `pipeline`
with each step's roles, inputs, outputs, review, limits and `long_run`.
Repeated `--check` options join the effective checks.

## In the dashboard

```bash
garuda web --read-only --allow-workspace .
```

Choose **Start**, then **Starters**, fill the fields, then **Preview command** and **Copy
command**. On Linux, a write-mode dashboard
(`garuda web --allow-workspace . --max-permission smart`) also shows **Start
flow** when the flow is ready and fits the permission ceiling. The dashboard
refuses flows it cannot own: a `worktree` isolation, a sign-off or check step, and a
`long_run` step on a native role. Parallel groups and `on_result` routes need
`approvals.owned_shapes: true`, and delegate steps (`research`,
`split-build-review`) need `approvals.owned_delegate: true`. See
[When a flow is copy-only](../guides/web-dashboard.md#when-a-flow-is-copy-only) and
[Web dashboard → Starters](../guides/web-dashboard.md#starters).

## With the native harness

Starters use whatever roles you configured, so a role with `harness: native`
works in any of them. For native-only roles, choose the model during set-up
with `garuda init --model native=YOUR_PROVIDER_MODEL`; no example model is
hard-coded. See [The native harness](../harness/index.md).

## Limits and gotchas

- `build-review` and `pair` need an independent coder and reviewer. With one
  harness and one model, readiness reports `needs-setup` and offers remedies:
  connect a second harness, use `run-with-role` with a check (no review), or
  copy the flow and set `review: {independent: false}` yourself.
- `ask-role` runs on the live workspace, not a snapshot: use an idle checkout.
- Supplied source paths are hashed references, not proof that the agent read
  them.

## See also

- [Ready-to-use workflows](../use-cases/workflows.md): the full tutorial with
  the reconnect example.
- [Worked example: Codex and Claude](../use-cases/codex-and-claude.md): every
  starter on subscription logins.
- [CLI reference](../reference/cli.md#garuda-starter-run): `garuda starter`.
- [Defining a flow](defining-flows.md#change-a-packaged-flow).

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    Run plan, build and review step by step.

    [:octicons-arrow-right-24: Start](first-flow.md)

-   :material-file-tree: **Defining a flow**

    ---

    Copy a packaged flow and change it.

    [:octicons-arrow-right-24: Read](defining-flows.md#change-a-packaged-flow)

-   :material-view-grid-outline: **Examples gallery**

    ---

    Complete `garuda.yaml` files to copy.

    [:octicons-arrow-right-24: Open](examples.md)

-   :material-play-circle-outline: **Run, watch and resume**

    ---

    Follow a flow and continue it after it stops.

    [:octicons-arrow-right-24: Read](run-watch-resume.md)

</div>
