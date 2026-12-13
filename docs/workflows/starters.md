# Starters and ready-made workflows

You do not have to write a flow to use one. Garuda ships ten **packaged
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

| Flow | Steps | Changes the workspace? |
|---|---|---|
| `plan-only` | scout → planner | No |
| `pair` | coder, reviewed by reviewer (up to three rounds) | Yes (the coder) |
| `plan-build-review` | planner → coder, reviewed by reviewer, who gets the plan and the patch | Yes (the coder) |
| `research` | one delegate step: a `lead` delegates web research to parallel `researcher` sessions and summarizes their notes; a `citer` adds citations | No, by a guardrail, not confinement (see below) |
| `scout-plan-build-review` | scout → planner → coder, reviewed by reviewer, who gets the plan and the patch | Yes (the coder) |
| `reviewed-plan` | scout → planner, reviewed by reviewer (up to three rounds), who gets the notes and the plan | No |
| `dual-review` | `reviewer` and `second-reviewer` in parallel, each writing findings on the workspace; a `lead` merges them into a summary | No |
| `team-build` | planner → coder → `qa` and `second-reviewer` in parallel → coder fixes their findings, reviewed once by reviewer, who gets the plan and the fix | Yes (the coder) |
| `gated-build` | planner → your sign-off on the plan → coder, reviewed by reviewer, who gets the plan and the patch | Yes (the coder) |
| `split-build-review` | a `lead` splits the task, up to three coders each edit their own part at the same time, Garuda combines their changes, reviewed by reviewer (up to two rounds), who gets the combined change | Yes (the coders) |

```bash
garuda flow list
garuda flow run plan-build-review -t "Add a --version flag"
garuda config show --flow plan-build-review
```

`plan-only`, `pair`, `plan-build-review`, `scout-plan-build-review`,
`reviewed-plan` and `gated-build` use the roles `scout`, `planner`, `coder` and `reviewer`, which
you define (`garuda init` proposes them). Their scout, planner and reviewer steps
are `write_policy: no-edits`, so on an external harness they need a
[confinement image](roles.md#read-only-roles-run-in-docker); without one, copy
the flow into your `garuda.yaml` and adjust it, as
[Your first flow](first-flow.md) does. A flow of the same name in your file
replaces the packaged one.

`research` uses the roles `lead`, `researcher` and `citer`, which plain `garuda init`
does not propose: run `garuda init --flows research`, or define them as `claude` roles with `permissions: smart`
([research-flow example](examples.md#research-flow)). It needs no confinement
image: its one delegate step runs every session on the host, in an empty scratch
directory under a guardrail (requests denied except a researcher's public web
fetches, and your workspace checked afterwards). That is a guardrail, not
confinement. Run it from a terminal with `garuda flow run research`, without
`--check`; a dashboard start refuses it. See [Research flows](research-flows.md).

### Parallel review flows

`dual-review` and `team-build` also use `second-reviewer`, and `team-build`
uses `qa`; `dual-review` ends with a `lead`. Plain `garuda init` does not propose
these roles (`garuda init --flows dual-review,team-build` does), and `garuda flow list` shows them as undefined until you add them,
for example:

```yaml
roles:
  reviewer:        {harness: claude, model_id: opus, permissions: readonly}
  second-reviewer: {harness: codex, model_id: MODEL_ID, permissions: readonly}
  qa:              {harness: claude, model_id: sonnet, permissions: readonly}
  lead:            {harness: claude, model_id: opus, permissions: smart}
```

Each contains a [parallel group](defining-flows.md#parallel-groups):
its members read one snapshot of the workspace at the same time. On an
external harness every member must be a `permissions: readonly` role, which
runs in Docker confinement, so it needs a
[confinement image](roles.md#read-only-roles-run-in-docker)
(`flow.parallel_reviewer_not_readonly` otherwise). In `dual-review` that
includes `reviewer`. The `lead` step is `no-edits` and needs the image too.
Run these two from a terminal with `garuda flow run NAME`: a checked run
(`--check`) stops when it reaches the group
(`flow.parallel_verification_unavailable`), and a dashboard start refuses them.

`dual-review` changes nothing. Its reviewers get only your task, so say there
what to review, for example
`garuda flow run dual-review -t "Review the uncommitted retry changes in client.py"`.
They see the workspace as it is, uncommitted changes included.

In `team-build` the final reviewer reviews the fix once: if it asks for
changes, the flow stops with `flow.review_changes_requested`. A second fix
would have to read the QA and second-review findings after the first fix
changed the workspace, and Garuda never hands a step findings about an
earlier version of the workspace (`flow.input_stale`).

The final reviewer's diff covers the `fix` step only: a read-only step cannot
read the earlier `build` patch once the workspace has moved on. The build
itself is reviewed by `qa` and `second-reviewer`.

### Gated build

`gated-build` is `plan-build-review` with a [sign-off step](defining-flows.md#sign-off-steps)
after the plan: the flow stops and waits for you before the build spends any
quota. Sign-off steps are off by default, so turn them on in your user
`~/.agent/garuda.yaml` first:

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
and the new plan waits for a new answer (up to two notes). The sign-off is not
a review: the reviewer still reviews the build.

While the setting is off, `garuda flow list` marks the flow
`needs approvals.signoff_steps: true (off)`, and `garuda flow run gated-build`
refuses before any session starts (`flow.signoff_disabled`). Plain `garuda init`
does not copy this flow into the file it proposes; `garuda init --flows gated-build`
turns the setting on, with a comment, and does. Run it from a terminal: a
dashboard start refuses a flow with a sign-off step (`flow.signoff_unsupported`).

### Split build and review

`split-build-review` gives one task to several coders at once. A `lead` splits
the task into parts, and each part lists the files or folders it may change.
Up to three `coder` sessions each work on one part, at the same time, in their
own copy of your workspace. Garuda then writes all their changes into your
workspace together, and `reviewer` reviews the combined change. If the
reviewer asks for changes, the whole step runs once more on top of that work.
See [Parallel editing](defining-flows.md#parallel-editing) and
[Review rounds on a parallel editing step](defining-flows.md#review-rounds-on-a-parallel-editing-step)
for the details.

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

Parallel editing is off by default. Turn it on in your user
`~/.agent/garuda.yaml`, and define a `lead` role, which plain `garuda init` does not
propose (`garuda init --flows split-build-review` proposes both, and a reviewer
independent of the lead and the coder). The lead and the coder must not be read-only:

```yaml
approvals:
  parallel_edits: true
roles:
  lead: {harness: claude, model_id: opus, permissions: smart}
  coder: {harness: claude, model_id: sonnet, permissions: smart}
  reviewer: {harness: codex, model_id: MODEL_ID, write_policy: no-edits}
```

```bash
garuda flow run split-build-review -t "Add a --json flag to export, with tests and docs"
```

The review loop works as in `pair`, with one fix round instead of two. When
the reviewer asks for changes, the lead plans again with the findings and the
workspace as it now is, new coders edit their own copies, and Garuda applies
their work on top of the first round's. The reviewer then reviews every change
from both rounds. A round reruns the lead and every coder, so the flow runs
at most 14 sessions for the build and 2 for the reviewer. If the reviewer
still asks for changes after the second round, the flow stops with
`flow.review_changes_requested`, as `pair` does when its rounds run out. Both
rounds' changes stay in your workspace. Start a new flow to go on: a resume
refuses (`flow.review_unresolved`).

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

The reviewer step is `no-edits`, so on an external harness it needs a
[confinement image](roles.md#read-only-roles-run-in-docker), as in the other
packaged flows.

While the setting is off, `garuda flow list` marks the flow
`needs approvals.parallel_edits: true (off)`, and
`garuda flow run split-build-review` refuses before any session starts
(`flow.parallel_edits_disabled`). Plain `garuda init` does not copy this flow into
the file it proposes; `garuda init --flows split-build-review` does. It runs from the CLI only: a checked run (`--check`) and
a dashboard start refuse a delegate step
(`flow.delegate_verification_unavailable`).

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
| `--variant pair --plan-artifact FLOW:STEP:ATTEMPT` | `build-review` from an earlier validated plan |
| `--flow` | `run-flow` |
| `--name`, `--bg`, `--isolation`, `--check` | Run-kind starters only |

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

Choose **Starters**, fill the fields, then **Preview command** and **Copy
command**. On Linux, a write-mode dashboard
(`garuda web --allow-workspace . --max-permission smart`) also shows **Start
flow** when the flow is ready and fits the permission ceiling. The dashboard
refuses flows it cannot own: a `worktree` isolation, parallel groups, delegate
steps (`research`, `split-build-review`), and a `long_run` step on a native role. See
[Web dashboard → Starters](../guides/web-dashboard.md#starters).

## With the native harness

Starters use whatever roles you configured, so a role with `harness: native`
works in any of them. For native-only roles, choose the model during set-up
with `garuda init --model native=YOUR_PROVIDER_MODEL`; no example model is
hard-coded. See [The Garuda harness](../harness/index.md).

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
