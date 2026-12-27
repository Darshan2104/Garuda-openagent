# Ready-to-use workflows

Garuda Starters are five packaged journeys (ask a role, plan a change, plan from feedback, build and review, run with a role) that give you a real result without writing a flow.

Starters sit on top of the roles, flows, checks, sessions and workspace
controls you already configure, and use your configured harnesses and models.
This page is for anyone with roles set up, on subscription harnesses or the
native harness. Preview shows the effective bindings, readiness, supplied
sources, review policy and the exact quoted equivalent Garuda command;
starting work is always explicit.

| Starter | Runs | Changes files? |
|---|---|---|
| `ask-role` | One no-edits role run (default: `reviewer`) | No |
| `plan-change` | The `plan-only` flow: scout → planner | No |
| `plan-feedback` | The `plan-only` flow, from feedback | No |
| `build-review` | `plan-build-review` (or `pair` with a selected plan) | Yes |
| `run-with-role` | One role run (default: `coder`), optionally checked | Yes |

```mermaid
flowchart LR
  ask["ask-role<br/>ask a question"] --> answer(["An answer,<br/>nothing changed"])
  plan["plan-change or<br/>plan-feedback"] -- "plan" --> result["starter result<br/>read the plan"]
  result -- "you choose to build it" --> build["build-review<br/>pair variant"]
  build -- "patch and review" --> done(["Changes in your<br/>working tree"])
  role["run-with-role<br/>one role, optional check"] --> done
```

Planning never starts implementation. You pick the plan and start the build
yourself.

## Before you start

- Garuda installed. See [Install](../guides/getting-started.md).
- At least one harness logged in with its own CLI (Claude Code, Codex or
  another), or a native provider and its credential.
- Roles. `garuda init` proposes them; the steps below run it.
- For an ACP role that must change nothing (the scout, planner and reviewer),
  a Docker confinement image. The steps below explain the choices.

## Quick example

Create the example project, set up roles and preview one starter. Nothing here
calls a model until you run a starter without `--preview`.

<div class="gd-steps" markdown>

1.  **Create the example project and run its tests**

    ```bash
    garuda starter example reconnect ~/garuda-reconnect
    cd ~/garuda-reconnect
    python -m pytest
    ```

    The command creates a small retry client (`client.py`, `test_client.py`,
    `pyproject.toml`, `AGENTS.md`) and commits it to a new local Git
    repository.

2.  **Let Garuda propose your roles**

    ```bash
    garuda init
    ```

    Review the proposal and confirm it in the terminal. To also get the
    roles and opt-in settings the other packaged flows need, run
    `garuda init --flows all`.

3.  **See which starters are ready**

    ```bash
    garuda starter list
    ```

    ```text title="What you should see before roles are set up"
    ask-role           needs-setup  Ask a configured role a question; not checked
    build-review       needs-setup  Build with an independent review; not checked
    plan-change        needs-setup  Plan a scoped change; not checked
    plan-feedback      needs-setup  Turn feedback into a plan; not checked
    run-with-role      needs-setup  Run a task as a chosen role; not checked
    Run `garuda starter run <id> --preview` to see what a starter needs.
    ```

    With roles, logins and confinement images in place, the starters you can
    run show `ready`.

4.  **Preview a plan, then run it**

    ```bash
    garuda starter show plan-change
    garuda starter run plan-change --goal "Add reconnect status using the current client" --exclude "Transport rewrite" --constraints "Preserve retry behavior" --source client.py --preview
    ```

    The preview starts nothing. Run the last command again without
    `--preview` to produce a plan, then go to [Plan a change](#plan-a-change)
    to read it and build it.

</div>

## Set up and try the reconnect example

The quick example above, in full.

Install and authenticate an official supported harness using its own CLI, or
configure a native provider and its credential. Garuda does not import vendor
subscription credentials. See [External harnesses](../guides/external-harnesses.md)
and [Configuration](../workflows/configuration.md). For a complete setup on Codex
and Claude Code logins, with results from every starter, see the
[worked example](codex-and-claude.md).

Choose a **new directory outside any existing Git repository**. Its parent must
exist and contain no symlinked path components. The command refuses existing
files/directories and links, creates only the selected project, and initializes
and commits its local Git repository. It neither installs dependencies nor runs
an agent. Git initialization failure leaves the new directory for inspection.

```bash title="All the commands of the quick example"
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
python -m pytest
garuda init
garuda starter list
garuda starter show plan-change
garuda starter run plan-change --goal "Add reconnect status using the current client" --exclude "Transport rewrite" --constraints "Preserve retry behavior" --source client.py --preview
```

Run the last command again without `--preview` to produce a plan. For native
inference, choose your exact model during setup with
`garuda init --model native=YOUR_PROVIDER_MODEL`. No example model is hard-coded.

The example starts with a synchronous retry client and six deterministic tests.
The task is to add observable disconnected/reconnecting/connected status and
new transition tests while retaining retry attempts and delays. Existing tests
protect retry behavior; passing them alone does not prove the new feature.
Neither the project nor these docs contain a staged agent result.

!!! warning "Read-only roles on Claude Code or Codex need Docker"
    An ACP step that must change nothing runs only inside a Docker
    confinement image you configure. Without one it refuses with
    `workspace.readonly_unenforced`. The paragraph below has the detail; the
    opt-in alternative without Docker is the
    [separated tier](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier),
    which covers read-only flow steps and reviewers.

`garuda init` proposes a read-only scout: confined when you have configured a
confinement image, otherwise an ask-first guardrail on Claude Code that runs
unconfined (see [Set up your roles](teams.md#set-up-your-roles)). **An ACP role with `permissions:
readonly`, and any ACP step that must change nothing (`write_policy: no-edits`,
such as the scout, planner and reviewer in the packaged flows and the
`ask-role` specialist), requires configured Docker confinement**; having a
logged-in host CLI alone is insufficient. Without it, that step refuses with
`workspace.readonly_unenforced` instead of running on the host. Readiness identifies a missing image or Docker executable
without probing Docker. Follow the [role confinement instructions](teams.md#keep-a-role-from-changing-anything)
and authorize/authenticate an appropriate image yourself. Runtime preflight still
proves the actual mount and permission boundary. No-edits output detection and
worktrees do not replace confinement. Native planning uses Garuda's read-only
tool guardrails. Planning and questions need neither independent reviewers nor
acceptance checks, but still require their runtime's authority prerequisites.

Use `garuda init --project` to propose local checks. Review and confirm in a
terminal; this writes and trusts the exact project configuration. If that file
changes later, review it with `garuda config trust`. Explicit `--check` below
selects an existing role-run acceptance check without requiring project trust.

## Plan a change

```bash
garuda starter run plan-change --goal "Add reconnect status" --requirements "Cover all status transitions" --exclude "Transport rewrite" --constraints "Preserve retry delay" --source client.py
```

The packaged `plan-only` flow runs scout → planner. The scout produces `notes`,
and the planner consumes them and produces a bounded `plan` artifact. Garuda
requires the declared artifact envelopes and guards no-edits steps; the model
chooses its investigation and plan. Supplied file paths/optional sections are
hashed references, not evidence that the agent read them.

The existing intent-equivalent entry is:

```bash
garuda flow run plan-only --task "Plan reconnect status; cover transitions; preserve retry delay; exclude a transport rewrite; inspect client.py"
```

For the exact structured task and current effective overrides, add `--preview`
to the starter and copy its printed `equivalent_command`. Configuration can
replace a packaged flow; inspect the preview instead of assuming its steps.

Read the result and inspect the full historical plan:

```bash
garuda starter result FLOW_ID --json
garuda flow show FLOW_ID
```

A flow stores no summary of its own, so its result has `output.text: null` and
`output.scope: "artifacts"`: the content is the validated `artifacts` entries in
the same result, and `output.pointer` names that field and the
`garuda flow show FLOW_ID` command. A single-session result keeps
`scope: "stored-summary"` with its possibly clipped stored final message. Withheld
output stays `scope: "withheld"` with no text in both cases.

No implementation starts automatically. To implement the selected plan, use the
result's explicit `FLOW:STEP:ATTEMPT` reference:

```bash
garuda starter run build-review --variant pair --plan-artifact FLOW_ID:plan:1
```

That requires a validated same-project completed producer, receipt/journal and
artifact identity. The full bounded plan and its original approved goal,
requirements, exclusions and constraints reach the next runtime. Missing,
changed, ambiguous or over-budget evidence refuses; a brief never substitutes
for the plan. Legacy plans without recorded constraints need explicit text.

## Plan from feedback

```bash
garuda starter run plan-feedback --feedback "Explain when reconnecting becomes connected" --current "Only connected is visible" --desired "Status follows the retry lifecycle" --constraints "Preserve retry behavior" --source client.py
```

This also uses scout → planner in `plan-only`, with feedback/current/desired
fields labelled in the runtime input. It produces notes and a plan, not a patch.
Garuda enforces the flow and artifact boundaries; the model decides what change
addresses the feedback. Its existing intent-equivalent entry is:

```bash
garuda flow run plan-only --task "Plan from feedback: explain when reconnecting becomes connected; preserve retry behavior; inspect client.py"
```

Add `--plan-artifact FLOW_ID:plan:1` when refining an earlier plan. New feedback
and constraints cannot silently erase that plan's recorded approved scope. Read
`starter result` and explicitly select implementation when the plan is ready.

## Build and review

```bash
garuda starter run build-review --goal "Add reconnect status" --requirements "Add deterministic status-transition tests" --exclude "Transport rewrite" --constraints "Preserve retry behavior" --source client.py --preview
```

The default `plan-build-review` flow runs planner → coder → reviewer. It requires
a plan, patch and structured review; the reviewer receives both the plan and the
patch, and a failed review can request bounded coder retries. The existing intent-equivalent command is:

```bash
garuda flow run plan-build-review --task "Add reconnect status with deterministic transition tests; preserve retry behavior; exclude a transport rewrite"
```

If trusted checks are configured, `build-review` selects them automatically.
You can request checks directly on any flow:

```bash
garuda flow run plan-build-review --task "Add reconnect status" --check "python -m pytest"
```

A validated `--variant pair --plan-artifact FLOW_ID:plan:1` uses the existing
`pair` flow instead. Both require configured independent coder/reviewer
identities under Garuda's existing review rule. Preflight is configured evidence;
the engine rechecks identities actually launched or consulted. Primary, fallback
and configured consult runtime aliases resolve through the same trusted registry;
unknown or disabled references cannot prove required independence. Exact model
IDs retain the existing pair comparison; an absent ID means harness default.

A single-harness setup often binds coder and reviewer to the same identity.
Readiness reports `needs-setup` and offers three explicit remedies:

1. Connect a second supported harness, authenticate it through its own CLI, and
   rerun `garuda init`; inspect its role bindings and authority prerequisites.
2. **Build and check:** run the coder starter below with your acceptance check.
   This has **no review** and cannot silently discard a selected plan handoff.
3. Author a same-name flow override in your own `garuda.yaml`. First inspect
   `garuda config show --flow plan-build-review`, copy the complete definition,
   then explicitly set its review's `independent: false`. This is labelled
   **review not independent**, including on early failure. Garuda creates no
   waiver for you.

On Linux, the flow owner keeps its workspace lease through cumulative evidence,
the final candidate, supervised checks, receipts and terminal publication. A
passing or failing check therefore refers to the recorded flow candidate. A
review verdict remains separate from execution outcome and never proves test
acceptance. With no authorized checks, verification is **unavailable**. A host
without the Linux check supervisor refuses checked-flow admission as unavailable,
and no weaker host fallback runs.

The flow starters (`plan-change`, `plan-feedback`, `build-review`) take no
execution options: `--check`, `--name`, `--bg` and `--isolation` refuse with
`starter.input_invalid: unknown fields: ['options']`. For explicit checks or a
flow in its own Git worktree, run the equivalent command yourself, for example
`garuda flow run plan-build-review --isolation worktree --check "python -m pytest" --task "…"`
(see [Run a flow in its own worktree](parallel.md#run-a-flow-in-its-own-worktree)).

## Run work as a role (Build and check)

```bash
garuda starter run run-with-role --role coder --goal "Add reconnect status" --requirements "Add deterministic transition tests" --constraints "Preserve retry behavior" --exclude "Transport rewrite" --source client.py --name reconnect-status --check "python -m pytest"
```

This uses the existing role-run path, preserving native/ACP selection, workspace
admission, permissions, configured fallbacks and acceptance owners. The model
chooses the patch; the existing acceptance command produces its own receipt for
the actual candidate. The existing intent-equivalent entry is:

```bash
garuda run --role coder --task "Add reconnect status and deterministic transition tests; preserve retry behavior; exclude a transport rewrite" --name reconnect-status --check "python -m pytest"
```

Inspect execution, review (**no review**) and verification separately with
`garuda starter result reconnect-status`. A passed historical receipt is evidence
of that command on that recorded candidate, not proof of all requirements or of
the current workspace. Missing or conflicting evidence stays unknown. This
run-kind starter also supports existing explicit `--bg` and `--isolation`
options; queued requests revalidate sources/configuration before dispatch.

## Ask the specialist

```bash
garuda starter run ask-role --question "Can reconnect status use the current retry client?" --source client.py --role reviewer --name reconnect-question
```

The configured reviewer is the default; select another compatible role with
`--role`. This is a one-shot role run with no-edits, rather than live messaging
with an already-running agent. The existing intent-equivalent entry is:

```bash
garuda run --role reviewer --no-edits --task "Using client.py, can reconnect status use the current retry client?" --name reconnect-question
```

Use an idle checkout. The run reads the live workspace, not a stable consult
snapshot; another writer can cause output withholding. Garuda does not certify
that the model read each supplied source or that its answer is correct. Inspect
`starter result reconnect-question`; withheld answers remain withheld.

## Preview or start in the dashboard

```bash
garuda web --read-only --allow-workspace .
```

Open the printed token URL and choose **Start**, then **Starters**. Select a journey and
workspace, fill its fields, then **Preview command** and **Copy command**.
Run the copied command explicitly in a terminal. The read-only dashboard never
shows **Start flow**. The preview shows configured
roles, permission posture, readiness/remedies, source digests, review policy,
invocation bounds and unknown cost. Changing inputs invalidates the preview;
preview again after source/configuration changes. The equivalent command uses
the ordinary flow/run CLI and records an ordinary session. Use
`garuda starter run` with the same fields to also record structured inputs/source provenance
and recompile at launch.

On Linux, start the dashboard without `--read-only` to run a flow-kind preview
from the browser:

```bash
garuda web --allow-workspace . --max-permission smart
```

After preview, **Start flow** appears only when the selected flow is ready and
its requested step permissions fit the dashboard ceiling. The browser sends a
fresh UUIDv4 operation plus the preview and server-authority digests. Garuda
durably admits that operation, recompiles its sources and configuration, and
revalidates them under the flow lease before the first child. Repeated clicks or
HTTP retries with the same operation return the same flow. A stale preview is
refused and asks for a new preview; an interrupted or restarted operation is
reported from durable evidence and is never automatically replayed. Follow its
link to the run's page for steps, approvals and final evidence. Run-kind journeys
show **Start run** (`run-with-role`) or **Ask role** (`ask-role`) under the same
rules; they run as one owned parent with one role step. Worktree/auto isolation
and background queue starts are supported on Linux. Background runs continue
after dashboard shutdown, with durable approvals in the inbox; see
[Web dashboard](../guides/web-dashboard.md#starters).

Use **Activity** to follow the resulting flow or role run. Its starter panel
shows recorded identities, artifacts, historical verification, review and
selected-session coverage separately. A completed validated plan offers
**Preview implementation of this plan**, which opens the `pair` build form with
that plan selected; it neither previews nor launches automatically. Missing
evidence remains unknown; ordinary runs disclose absent starter provenance.
See [Web dashboard](../guides/web-dashboard.md#starters).

## Run a configured flow

The five starters each run a fixed flow or role. To run your own flow, name it:

```bash
garuda flow list --workspace .
garuda starter run run-flow --flow plan-only --goal "Add reconnect status using the current client" --source client.py --preview
```

`run-flow` is not listed by `garuda starter list`; you reach it by its id.
`--flow` takes any flow `garuda flow list` shows. The flow is looked up by name
in the effective configuration; a definition is never supplied with the request.
A flow defined by the project's `garuda.yaml` (a repository that ships its own
flow) is selectable, as `garuda flow run` runs it. The preview says so plainly:
its origin, the defining file and whether that file is trusted, with the warning
`flow.project_source` asking you to review its steps before starting. Editing the
file after preview makes the start refuse until you preview again. What needs
trust still waits for it: untrusted project checks never run. The roles stay
yours: a step whose role's harness, model, agent, harness mode or effort the
project file chose refuses (`starter.project_role`); a project may only narrow
your roles. The JSON preview (`--preview --json`) adds a `pipeline` with each step's roles and their runtime, model,
effort and effective permission, its inputs, outputs, review, limits and
`long_run`, and the backstop an owned step gets (one hour when the step has no
`limits.deadline_min`). Unknown values are `null` with a reason. Repeated `--check`
options join the effective checks, which run at flow finalization on Linux. The
equivalent command is the ordinary `garuda flow run NAME --task …` with the same
compiled task.

??? note "Starting `run-flow` from the dashboard: what is refused, and how it resumes"
    A dashboard start (the same HTTP preview and start as the other starters, with
    `starter_id: run-flow`) refuses, at preview, flows the owned engine cannot run:
    a flow `isolation` other than `shared` (`starter.isolation_unsupported`),
    parallel groups (`starter.parallel_ownership_unavailable`: their members run
    in-process outside the owned worker supervision and approval broker; with
    `approvals.owned_shapes: true` each member runs as its own read-only owned
    worker instead and the group starts), `on_result` routes
    (`flow.branching_unsupported`, unless `approvals.owned_shapes` is on), a check
    step (`flow.branching_unsupported`, whatever the setting), a sign-off step
    (`flow.signoff_unsupported`), a delegate step
    (`flow.delegate_verification_unavailable`, unless `approvals.owned_delegate` is
    on), a `long_run` step on a non-ACP role (`flow.long_run_unsupported`) and step retries
    in a checked flow (`flow.retries_unsupported`, as with `--check`, unless
    `approvals.owned_shapes` is on). Run those
    with the equivalent command in a terminal. Step retries without checks run from
    the dashboard exactly as `garuda flow run` runs them, each attempt its own owned
    worker. A dashboard-started flow is never resumed automatically; it resumes
    explicitly through the dashboard's owned resume, under the plan and authority its
    start admitted ([Resume a dashboard flow](../guides/web-dashboard.md#resume-a-dashboard-flow)),
    and `garuda flow resume` refuses it with `flow.operation_managed`. A flow
    whose step was running when the dashboard's server was killed (SIGKILL, the OOM
    killer) or the machine rebooted resumes the same way once the restarted dashboard
    proves that step's process tree is gone (its supervisor, worker and lease owner
    dead, no process carrying the dead dashboard's lineage, nothing holding the
    workspace): the crashed attempt is settled as a stopped `flow.interrupted`
    attempt with its proof and the step runs again. When anything cannot be proved,
    the resume refuses `flow.interrupted_unsettled`, naming what is uncertain and what
    to do next, and the attempt is never replayed
    ([After a hard kill](../guides/web-dashboard.md#resume-a-dashboard-flow)).

## Inspect, interrupt and recover

`--json` exposes the same result data. Selected reads are bounded and report
coverage; limited pages, damaged receipts/journals/artifacts, missing child
identities and unknown schemas remain incomplete. Artifacts describe historical
bytes. Reading a result probes no active process, Git, model or network and
starts no action. Context sources such as `--source session:session-name` reuse existing
project authorization; a cross-project brief requires the explicit user grant.
Full plan handoffs remain same-project even with that grant.

Use Ctrl-C to interrupt foreground work. Then inspect the existing owners:

```bash
garuda sessions show SESSION_ID
garuda flow show FLOW_ID
garuda flow resume FLOW_ID
garuda approvals list SESSION_ID
```

Flow recovery quarantines an intent with no authoritative receipt rather than
replaying uncertain work. Resume continues only from its existing recovery
boundary. A checked CLI flow (`--check`, Linux) whose process was hard-killed
mid-step is the exception: once `garuda flow resume` proves the step's process
tree is gone it settles that attempt as a stopped `flow.interrupted` attempt and
runs the step again; otherwise it refuses with `flow.interrupted_unsettled`. A
flow that ran in its own worktree can also go back to an earlier step's files
with `garuda flow rollback FLOW_ID --to N`. Role continuation uses the existing `garuda run --resume SESSION_ID --task "Continue the recorded task"`
(and ACP recovery where applicable); starter commands add no new resume engine.
See [Recovery](../workflows/recovery.md). Preview and result
next actions are suggestions: checks, approvals, implementation and recovery
remain explicit actions.

Use [recipes](automate.md#run-a-multi-step-recipe) for custom prompt sequences.
Recipes retain their existing whole-recipe workspace lease and are not aliases
for artifact/review flows. Dashboard discovery and preview/copy remain available
in read-only mode. A Linux write-mode dashboard can start flow-kind and
supported run-kind previews through durable owned operations. Trusted
flow checks use the same flow owner whether admission came from CLI or dashboard.

For **Run with a role**, choose `worktree` isolation before Preview and Start to
keep the source checkout available for another editor. Choose `auto` to create
a worktree only when the source has a mutating owner. Source dirt is disclosed
and is not copied. The resulting parent and child sessions name the selected
worktree. An unchecked native **Ask a specialist** shares a read-only parent
lease with an editor; configured acceptance checks require exclusive ownership.
An ACP specialist requires Docker and a user-configured confinement image.
Its adapter may be installed only inside the image. The parent verifies the
read-only source mount and owns the container until removal is proved; no host
runtime or host vendor credentials are substituted.

## When something goes wrong

| You see | What it means | What to do |
|---|---|---|
| `starter.missing_roles` | The starter's flow names roles you have not defined (the message lists them) | Run `garuda init --flows FLOW` with the flow's name. It replaces your user `garuda.yaml` and keeps a backup, so copy your own roles back, or add the missing roles by hand |
| `needs-setup` in `garuda starter list` | Something the starter needs is missing, such as a role, a harness CLI, a confinement image or an independent reviewer | Run the starter with `--preview` to see what it needs |
| `workspace.readonly_unenforced` | A no-edits ACP step has no Docker confinement image | Configure an image; see [role confinement](teams.md#keep-a-role-from-changing-anything) |
| `build-review` stays `needs-setup` on one harness | Coder and reviewer have the same harness and model | Use one of the three remedies under [Build and review](#build-and-review) |
| `starter.input_invalid: unknown fields: ['options']` | A flow starter was given `--check`, `--name`, `--bg` or `--isolation` | Run the equivalent `garuda flow run` command yourself |
| `flow.operation_managed` | `garuda flow resume` on a flow the dashboard started | [Resume it from the dashboard](../guides/web-dashboard.md#resume-a-dashboard-flow) |

More help: [what to do when a flow stops](../workflows/recovery.md#what-to-do-when-a-flow-stops)
and [common first-run failures](../features/diagnostics.md#common-first-run-failures).

## Next steps

<div class="grid cards" markdown>

-   :material-account-switch: **Codex and Claude together**

    ---

    Every starter run on subscription logins, with results.

    [:octicons-arrow-right-24: Worked example](codex-and-claude.md)

-   :material-pencil-ruler: **Write your own flow**

    ---

    Change or add flows in `garuda.yaml`.

    [:octicons-arrow-right-24: Level 5](teams.md#write-your-own-flow)

-   :material-account-network: **Build a dynamic workflow**

    ---

    List a few agents and let a lead decide who does what.

    [:octicons-arrow-right-24: Tutorial](dynamic-workflow.md)

-   :material-monitor-dashboard: **Starters in the dashboard**

    ---

    Preview and start from the browser.

    [:octicons-arrow-right-24: Web dashboard](../guides/web-dashboard.md#starters)

</div>
