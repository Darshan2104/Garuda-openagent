# Level 5 · Build a team of roles

<span class="gd-level">Level 5</span> Name **roles** (scout, planner, coder,
reviewer), give each one a harness and an exact model, and chain them into
**flows** that plan, build and review a change.

**After this level you can:**

- set up roles with `garuda init` and check them with `garuda doctor`;
- run one task as a role, or a packaged plan → build → review flow;
- write your own flow in `garuda.yaml`, with review rounds, limits and long steps;
- let one role ask another for advice, and require a project's checks after every run.

This is the main path for Claude Code and Codex subscription users: roles and
flows run the harnesses you are logged in to, with no provider API key.

```mermaid
flowchart LR
  yaml["~/.agent/garuda.yaml<br/>roles"] --> role["garuda run --role coder"]
  yaml --> flow["garuda flow run<br/>plan → build → review"]
  yaml --> consult["consult<br/>one role asks another"]
  proj["project garuda.yaml<br/>checks"] -->|"garuda config trust"| verify["verification<br/>after every run"]
  click role "#run-a-task-as-a-role"
  click flow "#run-a-plan-build-review-flow"
  click consult "#let-one-role-ask-another"
  click verify "#require-checks-for-every-run-in-this-project"
```

## Before you start

- **Garuda installed.** See the [Quickstart](../overview/quickstart.md).
- **A harness or a model key.** Install and log in to at least one harness
  with its own CLI ([Install a harness](advanced.md#install-a-harness)), or
  configure a provider API key for native roles.
- **A Git repository** to work in. A review that must be independent needs a
  Git work tree to tell one candidate from the next.
- **For read-only roles on an external harness:** a Docker
  [confinement image](#keep-a-role-from-changing-anything). Without one, use
  the guardrail roles `garuda init` proposes.
- **For `--check` on a flow:** Linux. Elsewhere `garuda flow run … --check`
  refuses with `flow.verification_unavailable` before any step starts.

## Recipes on this page

| Recipe | Use it when | Command |
|---|---|---|
| [Set up your roles](#set-up-your-roles) | Each job should go to the right harness and model | `garuda init` |
| [Run a task as a role](#run-a-task-as-a-role) | One task should run with a role's harness, model and permissions | `garuda run --role coder -t "…"` |
| [Run a plan → build → review flow](#run-a-plan-build-review-flow) | You want a plan, an implementation and an independent review in one command | `garuda flow run plan-build-review -t "…"` |
| [Write your own flow](#write-your-own-flow) | A packaged flow is close, but not what you need | `garuda config show --flow plan-build-review` |
| [Let one step work for hours](#let-one-step-work-for-hours) | A build needs many turns | `long_run:` on a flow step |
| [Let one role ask another](#let-one-role-ask-another) | A coder should be able to ask a planner mid-task | `consult: [planner]` on a role |
| [Get an advisor's second opinion](#get-an-advisors-second-opinion-when-a-run-keeps-failing) | A stuck run should get advice from another model | `advisor:` in an agent definition |
| [Require checks for every run in this project](#require-checks-for-every-run-in-this-project) | A task counts as done only when the tests pass | `garuda config trust` |
| [Keep a role from changing anything](#keep-a-role-from-changing-anything) | A scout, planner or reviewer must only read | `write_policy: no-edits` on a role |
| [Isolate a native editing worker](#isolate-a-native-editing-worker) | A Python caller wants a child agent to edit a separate copy | `LocalEditingWorkers` (Python API) |
| [Move runtime limits into garuda.yaml](#move-runtime-limits-into-garudayaml) | Your limits still live in `settings.yaml` | `garuda config migrate` |

## Set up your roles

<p class="gd-facts">Writes: <code>~/.agent/garuda.yaml</code>, only after you confirm</p>

**Use it when** you use more than one model or harness and want each job to
go to the right one.

```bash
garuda init
garuda doctor
garuda config show
garuda config check --probe
```

**What happens**

<div class="gd-steps" markdown>

1.  **`garuda init` proposes the roles**

    It looks up which harnesses are on your `PATH` (it runs nothing) and
    proposes `scout`, `planner`, `coder` and `reviewer` roles: all on Claude
    Code when it is installed, otherwise spread over the harnesses it finds
    (and it says so). It shows the file and writes it only after you say yes.

    - Pass `--model HARNESS=ID` to fill in exact model IDs.
    - Pass `--flows NAME,...` (or `--flows all`) to also propose the roles and
      opt-in settings those packaged flows need, with independent reviewers
      ([details](../workflows/roles.md#roles-and-opt-in-settings-for-packaged-flows)).
      For example, `garuda init --flows gated-build,split-build-review`.
    - With every role on one harness, name two models so the reviewer differs
      from the coder:
      `garuda init --flows plan-build-review --model claude=sonnet --model claude=opus`.
      A plain `garuda init` leaves every role on the harness's default model,
      and a reviewed flow such as `plan-build-review` then stops with
      `flow.review_not_independent`.

    ??? note "How the read-only roles are proposed without a Docker image"

        Without a [confinement image](#keep-a-role-from-changing-anything),
        the scout, planner and reviewer are read-only by a guardrail, not
        Docker: `permissions: smart`, `harness_mode: default` and a read-only
        `approvals.allow` list, so every edit asks and is denied inside a
        flow; the packaged flows with `no-edits` steps are copied into the
        file without them (the `research` flow has none and is not copied).
        With `harnesses.claude.confinement.image` set, rerun `garuda init`
        for confined `no-edits` roles.

2.  **`garuda doctor` checks them**

    It checks the configuration and, for each harness your roles use, that it
    is installed and logged in. Every problem comes with a fix. It exits `1`
    on an error, so you can use it in scripts.

3.  **`garuda config show` prints what is in effect**

    The effective configuration and where each value came from.

4.  **`garuda config check --probe` asks each harness what it offers**

    It starts each external harness once, without a prompt, and checks each
    role's model, effort and permission mode against what that harness offers
    for the model. A model with no effort setting, or without the mode a
    role's `permissions` needs, is reported now instead of at launch. Without
    `--probe` it runs nothing. See
    [Configuration](../workflows/roles.md#a-roles-harness-mode).

    `garuda config check` also prints advice about a flow that is valid but
    weak, such as an editing step that nothing reviews or checks. Advice never
    changes the exit code or refuses a flow. See
    [Design advice](../workflows/defining-flows.md#design-advice).

</div>

A `garuda.yaml` you might end up with:

=== "Claude Code and Codex"

    ```yaml title="~/.agent/garuda.yaml"
    version: 1
    defaults: {role: coder}
    roles:
      scout:    {harness: claude, model_id: haiku, permissions: readonly, write_policy: no-edits}
      planner:  {harness: claude, model_id: opus, permissions: smart, write_policy: no-edits}
      coder:    {harness: codex, model_id: MODEL_ID, effort: high,
                 fallback: [{harness: claude, model_id: sonnet}]}
      reviewer: {harness: claude, model_id: sonnet, permissions: smart, write_policy: no-edits}
    ```

    Replace `MODEL_ID` with an exact model ID your Codex account offers. Both
    harnesses need their ACP adapters; `garuda doctor` prints the install
    steps. The `no-edits` roles here also need a Claude Code
    [confinement image](#keep-a-role-from-changing-anything); without one,
    use the guardrail shape `garuda init` proposes.

=== "Native harness"

    ```yaml title="~/.agent/garuda.yaml"
    version: 1
    roles:
      scout:    {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731, permissions: readonly, write_policy: no-edits}
      planner:  {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731, permissions: smart, write_policy: no-edits}
      coder:    {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731, consult: [planner]}
      reviewer: {harness: native, model_id: openrouter/qwen/qwen3-coder-next, permissions: smart, write_policy: no-edits}
    ```

    `garuda doctor` then reports:

    ```text title="What you should see"
    · config.ok: garuda.yaml read; roles: coder, planner, reviewer, scout
        fix: Nothing to do.
    ```

**Watch for**

- `harness` is a runtime ID from `garuda runtime list` (`native`, `claude`,
  `codex`, `cursor`, `opencode`, `pi`, `goose`, `omp`).
- `model_id` is used exactly as written, never matched loosely. For an
  external harness, Garuda selects that model in the harness before the first
  prompt, and refuses if the harness doesn't offer it.
- `write_policy: no-edits` makes a role [check that it changed
  nothing](explore.md#make-sure-a-run-changes-nothing).
- The file is strict: an unknown key or a bad value is refused with its full
  path before anything starts. Every key is in
  [Workflow configuration](../workflows/configuration.md).

## Run a task as a role

<p class="gd-facts">Uses: the role's harness, exact model, effort and permissions</p>

**Use it when** one task should run with a role's harness, model and
permissions, without a whole flow.

```bash
garuda run --role coder -t "Add input validation to the signup form"
```

```text title="What you should see"
[garuda] role coder: native (openrouter/deepseek/deepseek-v4-flash-0731)
```

**What happens**

- The role sets the runtime, model, reasoning effort and permission ceiling,
  as the matching flags would. A `--permission-mode` you pass combines with the
  role's ceiling, and the stricter one wins.
- With `defaults: {role: coder}`, every `garuda run` uses that role unless you
  pass `--runtime` or `--model`.
- `roles.<name>.agent: careful-coder` runs the role under one of
  [your agents](customize.md#create-your-own-agent). If `coder` uses an ACP
  harness, you can select the agent for one run with
  `garuda run --role coder --agent careful-coder -t "Add input validation"`.
  The same projection applies in both cases. Garuda uses the agent's effort,
  permission mode and added instructions, and refuses unsupported fields by name.

**Watch for**

- **If a harness isn't available**, a role's `fallback` list is tried once,
  before anything is sent: Garuda moves on only when the harness's CLI is
  missing, you're logged out, or a proven limit reading says its quota is used
  up until a reset that hasn't passed. It never falls back after a prompt was
  sent. The session records which harness was planned, which one ran, and why.
- A read-only or `no-edits` role on an external harness needs a
  [confinement image](#keep-a-role-from-changing-anything); without one it
  refuses with `workspace.readonly_unenforced`.

## Run a plan → build → review flow

<p class="gd-facts">Runs: one session per step · Holds: the workspace for the whole flow</p>

**Use it when** you want a plan, an implementation and an independent review
of it, in one command.

```bash
garuda flow run plan-only -t "Plan how to add a median(values) function to src/calc"
garuda flow run plan-build-review -t "Implement median(values)" --check "python -m pytest"
garuda flow show FLOW_ID
```

```text title="What you should see"
[garuda] scout (attempt 1): done
[garuda] plan (attempt 1): done
[garuda] verification: unavailable
{"flow_session": "1bf42dd5-db56-4259-86cd-407166a70cd7", "state": "completed"}

flow plan-only: completed
  scout (attempt 1): done; outputs: notes; claude; 15.6s
    prompt ~406 tok (1624 chars); sessions 1, turns 1, tool calls 3; …
  plan (attempt 1): done; outputs: plan; claude; 13.8s
    prompt ~526 tok (2101 chars); sessions 1, turns 1, tool calls 2; …
  measured 2 of 2 attempts: 2 session(s); …
```

The checked `plan-build-review` run adds the review and the check:

```text title="What you should see"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: passed (user-request)
{"flow_session": "a98619bc-89ab-4709-ab72-67bc224cb3d0", "state": "completed"}
```

Eleven flows ship with Garuda. [Packaged flows](../workflows/starters.md#packaged-flows)
has a diagram of each one and a table to help you pick:

| Flow | Steps | Changes the workspace? |
|---|---|---|
| `plan-only` | scout → planner | No |
| `pair` | coder, reviewed by reviewer (up to three rounds) | Yes (the coder) |
| `plan-build-review` | planner → coder, reviewed by reviewer (who gets the plan and the patch) | Yes (the coder) |
| `research` | one delegate step: a lead delegates web research to parallel researchers, then a citer adds citations ([Research flows](../workflows/research-flows.md)) | No, by a guardrail, not confinement |
| `scout-plan-build-review` | scout → planner → coder, reviewed by reviewer (who gets the plan and the patch) | Yes (the coder) |
| `reviewed-plan` | scout → planner, reviewed by reviewer (who gets the notes and the plan) | No |
| `dual-review` | reviewer and second-reviewer in parallel, then a lead merges their findings ([diagram](../workflows/starters.md#dual-review)) | No |
| `team-build` | planner → coder → qa and second-reviewer in parallel → coder fixes, and reviewer reviews the fix once ([diagram](../workflows/starters.md#team-build)) | Yes (the coder) |
| `gated-build` | planner → your sign-off on the plan → coder, reviewed by reviewer (who gets the plan and the patch); needs `approvals.signoff_steps: true` ([Gated build](../workflows/starters.md#gated-build)) | Yes (the coder) |
| `split-build-review` | a lead splits the task, up to three coders edit their own parts at the same time and Garuda combines their changes, reviewed by reviewer (up to two rounds); needs `approvals.parallel_edits: true` and a `lead` role; `--check` and dashboard starts also need `approvals.owned_delegate: true` ([Split build and review](../workflows/starters.md#split-build-review)) | Yes (the coders) |
| `orchestrate` | a lead decides turn by turn which agent does what and Garuda applies the accepted changes once, reviewed by reviewer (up to two rounds); needs `flows.orchestrate: true` in your user `settings.yaml` and a `lead` role ([Orchestrate](../workflows/starters.md#orchestrate)) | Yes (the agents) |

```mermaid
sequenceDiagram
  participant P as planner
  participant C as coder
  participant R as reviewer
  P->>C: plan
  P->>R: plan
  loop up to 3 rounds
    C->>R: patch
    R-->>C: findings (blocker / major)
  end
  R->>R: verdict: approved or changes requested
```

**What happens**

- Each step runs as its own session under its role. Steps pass typed
  **artifacts** (`plan`, `patch`, `review`, `findings`, `notes`, `summary`) and
  nothing else. A step's output becomes an artifact only inside a
  `<garuda-artifact type="plan">…</garuda-artifact>` block at the end of its
  answer.
- Read-only steps (`write_policy: no-edits`) are checked afterwards; if one
  changed the workspace, the flow stops and its output is withheld.
- The terminal reviewer runs immediately after each reviewed build. Its
  input artifacts must come from that build or a step that already ran.
- A reviewer that finds a `blocker` or `major` problem sends the coder back,
  with the findings, for up to `max_rounds` more rounds. The flow ends
  `review_approved` or `review_changes_requested`. A review is not
  verification.
- A reviewer may answer with the line format or a structured JSON review
  (`"version": 2`). Structured findings are checked strictly; an invalid one
  stops the flow and is never an approval.
- `--check` commands run on Linux only after every required step and review
  settles. With no checks, verification is `unavailable`.
- `garuda flow resume FLOW_ID` continues after the last finished step. It
  never replays a step blind.

**Watch for**

- **The reviewer must be independent.** It may not run as the same harness and
  model as the coder, one of the coder's fallbacks, or a role the coder may
  consult. Otherwise the flow stops with `flow.review_not_independent`.
- **A review is not verification.** Add `--check` to have Garuda run your
  tests against the result. On a host without the Linux supervisor,
  `flow run --check` refuses with `flow.verification_unavailable` before any
  step starts; no weaker host fallback runs.
- **A changed workspace stops the review.** If the workspace changes after the
  reviewed step, or while the review runs, the flow stops with
  `flow.review_stale_candidate`.
- **A missing artifact block stops the flow** with `flow.output_missing`.
- **An interrupted step is not always resumable.** See "Interruptions and
  resume" below.
- When a flow stops, [What to do when a flow stops](../workflows/recovery.md#what-to-do-when-a-flow-stops)
  lists the next command for each stop code.

??? note "The review packet: what the reviewer is given"

    - Before each review, the reviewer gets a **review packet**: the candidate it
      is reviewing (the reviewed step's session and workspace version), the files
      that step changed (or `unknown` if they weren't recorded), its own role and
      permissions, and a digest. The flow records the digest with the round. If the
      workspace changed after the reviewed step, or changes while the review runs,
      the flow stops with `flow.review_stale_candidate` instead of trusting a
      review of something else. A change list that session records cut short is
      marked incomplete, or `complete: null` when its full size wasn't recorded.
    - The packet includes diff excerpts for up to 200 changed files: 4 KiB per
      file and 32 KiB in total after UTF-8 JSON/HTML escaping of excerpt contents
      (packet metadata is additional). For example, run
      `garuda flow run pair -t "Fix the unbounded retry loop in retry.py"` with
      your no-edits reviewer role. The reviewer can cite the `retry.py` hunk in
      `diff.files` without running Git itself. Each entry names its path and exact
      shown/omitted patch-byte counts; binary files are named with their patch
      withheld. File omissions are counted too, or `null` if the manifest's total
      is unknown. Missing baselines and failed reads remain unknown, rather than
      empty diffs. The comparison uses the coder session's baseline commit, so it
      includes committed work; preexisting text in files already dirty at session
      start is labelled. Bounds limit the delivered excerpts; full Git output is
      temporarily spooled on the host to count omissions. Check receipts are
      excluded: acceptance checks run only after review settles. If the coder adds
      an `.env` containing `API_KEY=example-placeholder`, the shared secret-pattern
      redactor withholds that excerpt and marks its row `redacted: true`; its patch
      bytes count as omitted. Pattern detection is best effort, so avoid placing
      credentials in candidate files. Untracked symlink excerpts stay unknown and
      never follow a link into an outside directory. Empty or diagnostic-bearing
      Git failures also stay unknown.
    - That binding needs a workspace version that tells candidates apart, which
      only a git work tree has. Otherwise the packet says the binding is not
      enforced, and a review that must be independent stops with
      `flow.review_candidate_unknown` before the reviewer runs; with
      `independent: false` the review runs and is told the binding is unenforced.
    - If the reviewed step changed `garuda.yaml` or a `.agent/agents/` or
      `.garuda/agents/` definition, the packet also shows what Garuda's own loader
      made of it: loaded (with the keys that file supplied and any values withheld
      because the project file is not trusted), refused with the loader's error,
      `shadowed` by a same-name definition that takes precedence (named), or
      `not-loaded` when Garuda never reads that path, such as a nested
      `garuda.yaml`. A field the loader rejects
      or ignores is visible to the reviewer instead of only the text the author
      wrote. Loading only parses; nothing is run. When the change list is cut or
      its size unknown, this block is marked incomplete or unknown too.

??? note "Structured reviews"

    - A reviewer may answer with the line format or a structured JSON review
      (`"version": 2`) whose findings each give a severity, a workspace-relative
      path and line range, the message, the evidence and how to verify a fix.
      Structured findings are checked strictly; an invalid one stops the flow and
      is never an approval. A finding's `confidence` is the reviewer's own claim.

??? note "Checks on a flow (`--check`)"

    - Repeated `--check` commands run on Linux only after every required step and
      review settles. The parent flow keeps the workspace lease until candidate-bound
      receipts and the final verdict are published. `build-review` starters select
      authorized configured checks automatically. With no checks, verification is
      `unavailable`. On a host without the Linux supervisor, `flow run --check`
      refuses with `flow.verification_unavailable` before any step starts; no
      weaker host fallback runs.

??? note "How independence is decided"

    - The reviewer must be **independent**: it may not run as the same harness and
      model as the coder, one of the coder's fallbacks, or a role the coder may
      consult. Primary, fallback and configured consult aliases resolve to canonical
      runtime IDs through the trusted role registry. Unknown or disabled identity
      references cannot prove independence. Exact model IDs remain distinct; missing
      IDs retain the harness-default semantics. Otherwise the flow stops with
      `flow.review_not_independent`. An explicit `independent: false` waiver retains
      `policy: waived`; unresolved configured evidence is labelled unknown, not an
      independent review. Actual launched and consulted identities remain recorded.

??? note "Interruptions and resume"

    - If Garuda is killed mid-step, that step is quarantined, never replayed
      blind. `garuda flow resume FLOW_ID` continues after the last finished step.
      Ctrl-C or SIGTERM of a checked flow settles the step as a stopped
      `flow.interrupted` attempt, which resume runs again. After a hard kill
      (SIGKILL, the OOM killer, a reboot) of a checked flow, resume does the same
      only once it proves the step's whole process tree is gone; otherwise it
      refuses with `flow.interrupted_unsettled` and says what is uncertain. See
      [Crash continuation](../workflows/recovery.md#crash-continuation-checked-flows). Before
      checks begin, a checked CLI flow can retry a settled step failure, a missing
      output, an invalid review, or a confinement refusal; any other stop refuses
      with `flow.stop_not_resumable`. A failed review step can retry against the
      saved build candidate and must still approve it. Other unresolved reviews
      stop with `flow.review_unresolved`. Once the protected check phase has a
      durable intent, resume only reconciles records and reports incomplete or
      uncertain publication. `flow run` and `flow resume` print one line per
      attempt, such as `[garuda] build (attempt 2): done`; after a resume, attempts
      recorded before that command are marked `(earlier run)`.
    - In a flow **without** checks, Ctrl-C or SIGTERM during a step on a host
      harness also ends as a stopped `flow.interrupted` attempt that resume
      runs again, when Garuda finds no process left from the step. When it
      cannot prove that (a process is left, or the step ran in Docker or was a
      native step), the attempt is quarantined with `flow.quarantined` and you
      start a new flow. See
      [Interruptions and quarantine](../workflows/recovery.md#interruptions-and-quarantine).

!!! warning "Native roles in flows: two current limitations"
    - A native step's output is the summary it passes to `task_complete`, so
      its `<garuda-artifact>` block must be in that summary. If it isn't, the
      flow stops with `flow.output_missing`.
    - A read-only native step can still be held back by the completion
      checker, which asks for evidence that a read-only step can't produce.

    Until these are fixed, give native roles an agent that says so, and turn
    the checker off for read-only steps (allowed in your own agents only):

    ```yaml title="~/.agent/agents/flow-plan.yaml"
    # use garuda/reviewer for a review role
    version: 1
    extends: garuda/plan
    instructions:
      text: |
        When you finish, put every <garuda-artifact> block you were asked for
        inside the summary you pass to task_complete.
    completion:
      verifier: false
    ```

    Then set `agent: flow-plan` on the scout and planner roles.

!!! warning "External roles in flows"
    - A foreground flow answers no approval requests, so each external step
      runs in a [harness mode](../workflows/roles.md#a-roles-harness-mode)
      that fits it: a Claude Code coder in `acceptEdits`, a Codex coder in
      `workspace-write` (or `agent` with `permissions: auto`), and no-edits
      steps in Claude Code's `default` and Codex's `read-only`. Whatever a mode
      asks about is denied, so a Codex coder that runs tests needs
      `permissions: auto`.
    - Codex ends its turn when it is refused a command it needs, such as a test
      run in `read-only` mode. The step fails with the denied action named
      (`flow.step_failed`). Give no-edits roles instructions to read rather
      than run commands that write, as in the
      [worked example](codex-and-claude.md#1-set-up-once).

## Write your own flow

<p class="gd-facts">Configured in: <code>garuda.yaml</code> (yours or the project's)</p>

**Use it when** a packaged flow is close to what you want, or you need your
own steps, roles and review rounds.

Print a packaged flow, copy it into your `garuda.yaml` under `flows:`, and
edit it. A flow with the same name replaces the packaged one.

```bash
garuda config show --flow plan-build-review
```

```yaml title="garuda.yaml"
flows:
  plan-build-review:
    description: A plan, an implementation, and an independent review of it.
    steps:
    - id: plan
      role: planner
      write_policy: no-edits
      outputs: [plan]
    - id: build
      role: coder
      inputs: [plan]
      outputs: [patch]
      review: {by: reviewer, max_rounds: 2}
    - id: review
      role: reviewer
      write_policy: no-edits
      inputs: [plan, patch]
      outputs: [review]
```

More in the [Workflows section](../workflows/index.md).

A flow or a step can also set:

```yaml title="garuda.yaml"
flows:
  plan-build-review:
    isolation: worktree          # run in the flow's own Git worktree (or: shared)
    limits: {deadline_min: 120}  # the default for every step
    steps:
    - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
    - id: build
      role: coder
      inputs: [plan]
      outputs: [patch]
      review: {by: reviewer, max_rounds: 2}
      limits: {deadline_min: 240, silence_min: 15, tool_silence_min: 60}
    - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
```

**What happens**

- `limits` bound a step in whole minutes. At `deadline_min` Garuda cancels the
  turn and stops the flow with `flow.step_deadline`. An external step whose
  harness sends nothing for `silence_min` (while no tool call runs and no
  approval waits) stops with `flow.step_silent`; during a tool call
  `tool_silence_min` (default 120) applies instead. `garuda flow resume` runs
  the stopped step again. A checked step without `deadline_min` is killed by a
  one-hour backstop and the flow is quarantined, so give a checked step that may
  run longer a deadline. See [Step limits](../workflows/long-running-steps.md#step-limits).
- `isolation: worktree` works like `--isolation worktree`, with a checkpoint
  after every step; see [Run a flow in its own worktree](parallel.md#run-a-flow-in-its-own-worktree).
- `retries: N` (0 to 10) reruns a plain step that failed. A reviewed step
  reruns through `review.max_rounds` instead, and the terminal reviewer of a
  reviewed flow can't set it. A flow run with `--check` refuses step retries
  (`flow.retries_unsupported`) unless `approvals.owned_shapes` is on.
- A **parallel group** (`{id: audit, parallel: [security, tests], inputs: [patch], outputs: [findings]}`)
  runs several read-only reviewers on one snapshot at once; a later step
  receives all their findings. External members must be `permissions: readonly`
  roles with a [confinement image](#keep-a-role-from-changing-anything), and a
  checked flow refuses a group (`flow.parallel_verification_unavailable`)
  unless `approvals.owned_shapes` is on. See
  [Flow steps](../workflows/defining-flows.md#steps).

**Watch for**

- A flow that needs a role you haven't defined refuses and lists the roles it
  needs.
- The file is strict: an unknown key or a bad value is refused with its full
  path before anything starts. Run `garuda config check` after every edit; it
  also prints [design advice](../workflows/defining-flows.md#design-advice)
  for a flow that is valid but weak.

??? note "More a flow can do (each is off until you turn it on)"

    | You want | Use | Read |
    |---|---|---|
    | The flow to wait for you between two steps | A sign-off step, with `approvals.signoff_steps: true`; answer with `garuda flow signoff` | [Sign-off steps](../workflows/defining-flows.md#sign-off-steps) |
    | "Check fails, fix, check again" in one flow | Branching on a step result, with a required loop limit | [Branch on a step result](../workflows/defining-flows.md#branch-on-a-step-result) |
    | A step that runs your tests and launches no agent | A check step | [Check steps](../workflows/defining-flows.md#check-steps-run-a-command-and-branch-on-pass-or-fail) |
    | Several coders editing their own parts at once | Parallel editing, with `approvals.parallel_edits: true` | [Parallel editing](../workflows/defining-flows.md#parallel-editing) |
    | A lead agent that decides who does what (a dynamic workflow) | An `orchestrate` step, with `flows.orchestrate: true` in `~/.agent/settings.yaml` | [Build a dynamic workflow](dynamic-workflow.md) |
    | Safe defaults for silent agents, outages and failed read-only steps | `flows.protections: true` in `~/.agent/settings.yaml` | [Protections](../workflows/defining-flows.md#protections-flowsprotections) |
    | A message when a flow stops, pauses, waits or finishes | `notify:` in `~/.agent/settings.yaml` | [Get told when a flow stops or waits](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits) |
    | The machine to stay awake while a flow runs | `flows.keep_awake: true` in `~/.agent/settings.yaml` | [Keep the machine awake](../workflows/run-watch-resume.md#keep-the-machine-awake) |
    | A pull request from an approved worktree flow, and CI failures sent back to the coder | `garuda flow publish` and `garuda flow follow` | [Publish and follow](../workflows/publish-and-follow.md) |
    | To run flows from a Python program | The SDK's `Flows` | [Run workflows from Python](../sdk/workflows.md) |

Runnable `garuda.yaml` files for these shapes (a review loop, mixed
harnesses, a parallel review group, an overnight worktree step) are in the
repository's [`examples/`](https://github.com/Darshan2104/Garuda-openagent/tree/main/examples)
folder; [Your first flow](../workflows/first-flow.md) walks through one.

### Let one step work for hours

**Use it when** a build needs many turns and should stay in one step. Give it `long_run`, and
Garuda keeps prompting the same harness session until the step's outputs are
there, starting a fresh session with a brief of the work so far when one gets
long, and pausing the flow when the step stops making measurable progress:

```yaml title="garuda.yaml"
flows:
  long-build:
    steps:
    - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
    - id: build
      role: coder            # an ACP harness role (Claude Code, Codex, ...)
      inputs: [plan]
      outputs: [summary]
      long_run: {max_hours: 10, session_turns: 15, no_progress_turns: 3}
```

```bash
garuda flow run long-build -t "Port the parser to the new AST, one module per turn"
garuda flow show latest     # turns, harness sessions and repairs per step
```

Each turn is recorded in the attempt's progress file; see
[Long steps](../workflows/long-running-steps.md#long-steps-the-turn-loop).

## Let one role ask another

<p class="gd-facts">Runs: the other role read-only, on a snapshot · Configured in: your <code>garuda.yaml</code></p>

**Use it when** a coder should be able to ask a planner or a stronger model a
quick question mid-task.

```yaml title="garuda.yaml"
roles:
  coder:   {harness: native, model_id: MODEL_A, consult: [planner]}
  planner: {harness: native, model_id: MODEL_B}
```

```bash
garuda run --role coder -t "Use the consult tool to ask the planner which edge cases median(values) must handle, then summarize"
```

```text title="What you should see"
[garuda] consults: 1 (1 answered)
```

**What happens**

- The coder gets a `consult` tool that can only target the roles you listed.
- Each question runs the target as its own **read-only** session on a
  separate snapshot of the workspace. It can't edit your files or run
  commands, and the snapshot is checked afterwards.
- The answer comes back as labelled, untrusted advice. It isn't verification.
- Limits in `consults:` cap questions per session, time, and question and
  answer size. The time limit includes snapshot capture. The check that the
  snapshot is unchanged after the answer gets up to 15 more seconds, so an
  answer near the limit isn't lost. A consulted role can't consult in turn.
- `garuda sessions show` lists each consult (who asked whom, the outcome,
  how long it took) but never the question or answer text.
  For a capped run, inspect the asker's session for the shared spend snapshot;
  each consult child's events and receipt retain its own usage, and its metadata
  omits the shared `spend_gate` snapshot.

**Watch for**

- Native targets work everywhere. An external target runs only inside the
  Docker read-only confinement described [below](#keep-a-role-from-changing-anything).
  With `--max-run-tokens` or `--max-run-cost-usd`, native consult calls share
  the asker's run-tree cap. ACP targets refuse with `consult.spend_unsupported`
  before dispatch because Garuda cannot meter their model calls. Without caps,
  ACP consult usage stays separate and may be unknown.
  An external harness can't *ask* yet; see
  [External harnesses](../guides/external-harnesses.md#consult-transport).
- In a flow, an external step's `consult` grant is inert: flow steps attach no
  consult host. The step session records `consult_exposure`, and `flow run` and
  `flow show` print `consult not offered: consult.transport_unsupported: flow
  steps do not attach a consult host` once per attempt.

## Get an advisor's second opinion when a run keeps failing

<p class="gd-facts">Opt-in · Uses a role you already let it consult · Advice only</p>

**Use it when** you want a stronger or different model to look in once a run
is stuck, or at its first plan or completion claim, without letting it act.

```yaml title="garuda.yaml"
# the coder may consult the planner
roles:
  coder:   {harness: native, model_id: MODEL_A, consult: [planner], agent: careful}
  planner: {harness: native, model_id: MODEL_B}
```

```yaml title=".agent/agents/careful.yaml"
version: 1
extends: garuda/build
advisor:
  role: planner     # must be one of the coder's consult targets
  max_notes: 2      # delivered notes per run (default 2)
  checkpoints: [repeated-failure, plan-ready, candidate-ready]
```

```bash
garuda run --role coder --max-run-tokens 400000 --max-run-cost-usd 2 -t "Fix the failing tests; ask the planner at the configured checkpoints"
```

The caps cover the coder and its native planner consults together. Tokens are
reserved before each call; dollars stop further calls after reported spend
reaches the cap, so an in-flight call can overshoot. Unknown cost stays unknown;
an unpriced completed consult stops further admission under a dollar-only cap.

**What happens**

- With `checkpoints` omitted, only three consecutive failed tool steps trigger
  advice, at the existing stuck-agent nudge. The example also selects the first
  successful nonempty `todo` or `update_goal(plan=...)` and the first completion
  claim. Plan-ready and candidate-ready each run at most once; `checkpoints: []`
  disables all checkpoints. Unknown checkpoint names refuse the definition.
- Each checkpoint uses the ordinary consult path: read-only, on a snapshot,
  with its own receipt. Candidate advice arrives before the completion gate and
  can give the run one more ordinary turn to weigh it, within existing turn and
  deadline limits. The agent must submit again through the same gate.
- Its answer arrives before the next turn, labelled as advice. It cannot grant
  permissions, approve or verify work, or replace an independent review.
- Notes must cite a path, quoted command or quoted error in the bounded brief,
  or a workspace path whose existence the Environment can confirm. This cheap
  citation check does not establish that the advice is correct. Uncited notes
  are suppressed as `no evidence cited` and do not spend the note cap.
- All selected checkpoints share the note cap; repeated advice is dropped.
  An advisor that fails or is busy changes nothing about the run. Stop/cancel and deadline or
  turn exhaustion suppress advice; late answers never resume a cancelled or
  ended run. Provider quota failures do not create an advisor retry or restart.
  Consult admission, limits and receipts stay in force alongside the shared
  run-tree spend gate. A refused advisor model call records failed advice and
  leaves the run's permissions and completion requirements unchanged.
- Each request, delivered note and suppression is an `advisor` event in the
  session.

**Watch for**

- If `advisor.role` isn't one of the role's consult targets, no advisor runs
  and the session records why.
- Unknown checkpoint names refuse the agent definition.
- An ACP consult target refuses with `consult.spend_unsupported` when the run
  has a token or dollar cap, as [above](#let-one-role-ask-another).

## Require checks for every run in this project

<p class="gd-facts">Configured in: <code>garuda.yaml</code> at the project root · Runs only after: <code>garuda config trust</code></p>

**Use it when** every task in a repository should count as done only when its
tests pass.

```bash
garuda init --project
```

`init --project` proposes checks from the repository's marker files
(`pyproject.toml`, `package.json`, …). Or write the file yourself:

```yaml title="garuda.yaml"
version: 1
checks:
  - run: python -m pytest -q
```

Until you trust it, runs ignore the checks and say so:

```text title="What you should see"
[garuda] config.project_untrusted: this project's garuda.yaml is not trusted as it is now; ignoring checks[0] (review it with `garuda config trust`)
```

```bash
garuda config trust
```

```text title="What you should see"
[garuda] /path/to/project/garuda.yaml (sha256 cff6f5f7e845bb49) would run:
  check: python -m pytest -q
Trust exactly this file? Any later change needs trust again. [y/N] y
[garuda] trusted /path/to/project/garuda.yaml at sha256 cff6f5f7e845bb49
```

From then on, every run ends with the check:

```text title="What you should see"
[garuda] verification: passed (trusted-project)
```

**What happens**

- Trust covers those exact bytes in that repository.
- A project file can add checks and flows and narrow your roles. It can't add
  harnesses, fallbacks or consult grants, or raise a permission ceiling.

**Watch for**

- Any edit to the file needs trust again, and a symlinked `garuda.yaml` is
  refused.
- Trusting needs a terminal; a headless run never creates trust.

## Keep a role from changing anything

<p class="gd-facts">Native: read-only guardrail · External: read-only Docker container</p>

**Use it when** a scout, planner or reviewer must only read.

```yaml title="garuda.yaml"
roles:
  reviewer: {harness: claude, model_id: sonnet, permissions: smart, write_policy: no-edits}
```

**What happens**

- `write_policy: no-edits` on a role (or a flow step) refuses edits and
  commands and checks the workspace afterwards, like
  [`--no-edits`](explore.md#make-sure-a-run-changes-nothing).
- A role on an **external** harness with `permissions: readonly` or
  `write_policy: no-edits` runs only
  inside a Docker container that Garuda first proves is confined: your
  workspace mounted read-only, a small writable scratch directory, a non-root
  user with no capabilities, and no Docker socket, home directory or
  credentials. Install and log in to the harness inside your own image, then
  name it in your `garuda.yaml`:

    ```yaml title="garuda.yaml"
    harnesses:
      claude:
        confinement:
          image: my-claude-acp:latest
    ```

**Watch for**

- Without an image, Docker, or a passing proof, the role refuses with
  `workspace.readonly_unenforced`; it never falls back to running on the
  host.
- With no image, you can opt in to a weaker tier for one harness in your user
  file: `harnesses.<id>.readonly_without_docker: copy`. It is labelled
  separated, not confined. See
  [Read-only steps without Docker](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier).

## Isolate a native editing worker

!!! note "Native harness, Python API only"
    This section and the editing-worker sections after it are for Python
    callers of Garuda's native harness, which needs a provider API key. Roles
    and flows on Claude Code or Codex don't use them; skip to
    [Move runtime limits into garuda.yaml](#move-runtime-limits-into-garudayaml).

**Use it when** a Python program drives the native harness and a child agent
should edit a separate copy that you check before integrating.

This opt-in Python API defaults to one editing worker at a time, with bounded
concurrency available below. Each child edits a detached Git snapshot repository.
Ordinary subagents keep their existing behavior. The parent must hold a mutating workspace lease, and the child profile must declare
an [output schema](customize.md#delegate-a-typed-result). For example, save
`editor.yaml` and `edit-result.json` in your agents directory:

```yaml title="editor.yaml"
version: 1
extends: garuda/build
output:
  schema: edit-result.json
limits:
  max_turns: 10
```

```json title="edit-result.json"
{"type":"object","properties":{"summary":{"type":"string"}},"required":["summary"]}
```

Pass an already configured model and a trusted check image with your project's
dependencies to this function:

```python
from garuda.core.editing_worker import LocalEditingWorkers
from garuda.core.events import EventStore
from garuda.core.permissions import PermissionEngine
from garuda.core.subagent import DelegationBudget, SubagentRunner
from garuda.interfaces.run_guard import WorkspaceLeaseGuard
from garuda.tools import default_tools
from garuda.workspace.local import LocalEnvironment


async def edit_with_worker(model, workspace, agents_dir, check_image):
    env = LocalEnvironment(workspace)
    events = EventStore()
    permissions = PermissionEngine(workspace_root=env.workspace_root)
    guard = WorkspaceLeaseGuard(env.workspace_root, events.session_id,
                                capacity_key="native")
    guard.acquire()
    guard.start_heartbeat()
    workers = LocalEditingWorkers(guard, checks=["pytest -q"], image=check_image)
    runner = SubagentRunner(
        model, env, events, workspace_root=env.workspace_root,
        agents_dir=agents_dir, parent_permissions=permissions,
        parent_tools=default_tools(), budget=DelegationBudget(max_launches=2),
        editing_workers=workers,
    )
    try:
        result = await guard.race(runner.run(
            "editor", "Fix the failing test and return a summary.", editing_worker=True,
        ))
        candidate = result.metadata.get("editing_worker", {})
        if candidate.get("state") != "ready":
            return result
        # Inspect the typed result and retained patch before explicitly integrating.
        return await guard.race(workers.integrate(
            candidate["candidate_id"], candidate["provenance_digest"], env=env,
            session_id=events.session_id, permissions=permissions,
        ))
    finally:
        await guard.release()
```

For a native model-driven parent, pass the same service through
`AgentConfig(editing_workers=workers)`. `invoke_subagent` then accepts
`editing_worker: true`; its handoff supplies `candidate_id` and
`provenance_digest` for the separate `integrate_editing_worker` tool. Ordinary
calls omit the flag. Children cannot receive this integration tool.

Checks run in Docker against the exact candidate mounted read-only without
network or host home. Missing checks, Docker or a passing check refuse
integration. A failed check's refusal carries `check`: its exit code (or
`timed_out`) and its output tail, redacted and at most 2000 characters, in the
integration result, the `editing_worker` event and the worker's receipt. The
candidate is written for the check under the global worktrees directory
(`worktrees/.checks`), not the system temporary directory, so a Docker VM that
shares only your home directory (Colima on macOS) can mount it. The captured parent files, staged index and HEAD must still match admission;
even nonconflicting parent edits make a sibling candidate stale. Integration
applies the patch without merging, staging, or moving refs. Existing parent dirt
is part of the child's base.

Workers require local environments in this slice; Docker, remote, sandbox and
tmux editing-worker requests refuse while their ordinary subagents keep working.
Local permission screening and workspace separation are guardrails, not
confinement. Children use the same model, shared delegation bounds and a
narrowed built-in toolkit. A finite native capacity must have room for the
parent and children. Workers reserve against the configured native ceiling,
or the service's `max_concurrent` when no native ceiling is configured. A parent
native slot counts against that ceiling, so two workers plus a reserved parent
need at least three slots. Repositories and receipts use the global worktrees
directory.
Active-child cancellation, observed background launches and uncertain child cleanup
retain worker ownership and block editing-worker retries. Cancelled integration
settles its checker and retains an uncertain candidate. Settled integrated workers
and unchanged terminal workers retire automatically, including safe recovery on
later editing-worker admission. There is no restart integration or replay.
No parallel latency or cost improvement is claimed.

### Run bounded concurrent editing workers

Using the held parent guard and configured runner from the example above:

```python
async def edit_in_parallel(runner, guard, check_image):
    workers = LocalEditingWorkers(
        guard, checks=["pytest -q"], image=check_image, max_concurrent=2,
    )
    runner.editing_workers = workers
    results = await guard.race(runner.run_editing_workers([
        ("editor", "Implement alpha and return a summary."),
        ("editor", "Implement beta and return a summary."),
    ]))
    # Results follow request order. Review each result and patch before selecting.
    chosen = results[0].metadata.get("editing_worker", {})
    if chosen.get("state") != "ready":
        return results, None
    integration = await guard.race(workers.integrate(
        chosen["candidate_id"], chosen["provenance_digest"], env=runner.env,
        session_id=runner.events.session_id, permissions=runner.parent_permissions,
    ))
    return results, integration
```

`max_concurrent` accepts integers from 1 through 8 (booleans refuse). Empty or
oversized batches launch nothing. A disabled service, busy runner, disallowed
profiles, depth, launch budget and deadline checks refuse the whole batch before launch.
The runner charges one shared delegation launch per request, then uses a
`TaskGroup`; child exceptions propagate as `BaseExceptionGroup` and cancel
siblings. Cancellation and crashes quarantine each live child independently.

Each worker has its own capacity holder, lease identity and heartbeat. Capacity
contention settles as `worker.capacity_unavailable` when no ownership began;
other children can still finish. The root spend gate and delegation budget are
shared unchanged. Children use the parent's approval handler and relocated
permissions. Screening workspace state and approval requester identity are
task-local context variables. The root broker presents attached answerers one
at a time in park order, including SDK callbacks. A terminal request looks like:

```text
[garuda] approval (2 waiting): worker worker-12345 · agent editor · depth 1
  bash({'command': 'echo alpha'})
Approve? [y/N]:
```

The count is a snapshot of unanswered, unexpired asks at presentation time,
including the current ask. Terminal approval users must share one event loop,
as CLI run/chat do. Concurrent loops in different threads are not serialized;
do not replace a loop while a withdrawn input read remains outstanding.

`garuda approvals list latest` appends `worker <id> agent editor depth 1` to
child requests. For full requester identity and its ceiling fingerprint:

```bash
garuda approvals list latest --json
```

Queued asks remain available there and on the dashboard's **Approvals** page,
answerable by id and digest. Every allow rechecks root and requester ceilings;
identical actions from siblings require separate answers. There is no remembered
or always-allow grant.

Cancellation, timeout, disconnect or another channel's answer withdraws the
attached prompt. Queued time counts toward expiry, and a settled queued ask is
never presented. On a macOS or Linux terminal a withdrawn prompt stops its
stdin reader before it takes a line, so an approval answered from another
terminal or the dashboard consumes no input and the run exits normally when it
finishes. Elsewhere (piped stdin, Windows) terminal input cannot be interrupted:
the next line belonging to a withdrawn prompt is discarded and the current
prompt is printed again. That read can still compete with chat's own `input()` or the cross-project
resume confirmation's input for a subsequent line;
it never applies that line to another approval. Root prompts remain unlabelled.

Integration refuses `worker.busy` while any run or another integration is live.
After all children settle, integrate candidates one at a time. Disjoint stale
siblings rebase onto this service instance's own successful integrations and
re-run confined checks on the combined tree. Parent HEAD, symbolic ref and staged
index must match admission; changed paths must be disjoint even after NFC/casefold
and directory ancestry comparisons. New aliases in file or directory-prefix
spellings refuse too: `D/x.txt` and `d/y.txt` cannot rebase together, while
`d/x.txt` and `d/y.txt` can. Git ignore/attributes/modules basenames are excluded
regardless of case; symlink/gitlink changes refuse.
For example, siblings editing `a.txt` and `b.txt`
can both integrate; siblings editing the same file cannot. Successful receipts
include `rebase: {base_tree, onto_tree, rebased_tree, paths, drift_paths}`.
Overlap or outside drift still returns `integration.stale_base` with a
`rebase.reason` (such as `overlap` or `unattributed_drift`). Parent changes during
checks still refuse. There is no content merge, retry of refused candidates or
rebase across a service restart. A new lineage edge requires a post-apply parent
snapshot equal to the checked tree. If that best-effort capture fails or differs,
the completed integration remains recorded, but adds no lineage edge to
authorize later stale siblings. Receipt tree IDs identify the checked tree;
they do not provide isolation from concurrent external writes.
Only the same service instance's currently live
`admitted`/`running` siblings are exempt from admission uncertainty checks.
Uncertain siblings, other service instances' live workers and exited runs whose
receipts still say running block later admission and integration.
Non-local backends remain open. Approval prompts from concurrent workers are
serialized and attributed.

### Let the model fan out editing workers

A trusted Python caller can enable `fan_out_editing_workers` for a native parent.
The service alone keeps existing callers sequential; the separate
`AgentConfig.editing_worker_fanout` flag defaults to `False`. Profiles, project
settings, CLI, dashboard and ACP entry points cannot enable it. Use a local Git
workspace and an `editor` profile with an output schema, as above:

```python
from garuda.core.loop import DefaultAgent
from garuda.types import AgentConfig


async def model_edits(model, workspace, agents_dir, check_image):
    env = LocalEnvironment(workspace)
    events = EventStore()
    permissions = PermissionEngine(workspace_root=env.workspace_root)
    guard = WorkspaceLeaseGuard(env.workspace_root, events.session_id,
                                capacity_key="native")
    guard.acquire()
    guard.start_heartbeat()
    try:
        config = AgentConfig(
            editing_workers=LocalEditingWorkers(
                guard, checks=["pytest -q"], image=check_image, max_concurrent=2,
            ),
            editing_worker_fanout=True,
            subagents=["editor"],
        )
        return await guard.race(DefaultAgent().run(
            "Use editing workers for alpha and beta; return both candidates for review.",
            model, env, default_tools(), config=config, events=events,
            permissions=permissions, agents_dir=agents_dir,
        ))
    finally:
        await env.aclose()
        await guard.release()
```

The model can issue this call (the default `integrate` is `"none"`):

```json
{"tasks":[{"profile":"editor","task":"Implement alpha."},
          {"profile":"editor","task":"Implement beta."}],"integrate":"none"}
```

The schema bounds `tasks` by the service's `max_concurrent` and enumerates an
explicit subagent allowlist. Each item requires only `profile` and `task`;
unknown keys, empty tasks and tasks over 20,000 characters refuse before launch.

The version 1 canonical JSON response lists workers in request order:

| Outcome | Meaning |
|---|---|
| `refused` | Worker admission refused; inspect `code` |
| `failed` | Child did not produce a successful ready candidate |
| `quarantined` | Child cleanup or integration is uncertain; retain ownership |
| `ready` | Isolated candidate is available; parent files are unchanged |
| `integrated` | Existing checked integration applied the candidate |
| `stale_base` | Parent drift cannot be safely rebased (`integration.stale_base`) |
| `integration_refused` | Integration checks or parent permissions refused |

`candidate_id` and `provenance_digest` identify ready candidates. `child_result`
uses the ordinary typed inline, referenced or unavailable delivery contract.
After an integration attempt, the pre-integration receipt `state` is omitted;
read `outcome` and `integration.state` for the integration result. A refused
integration can leave the retained candidate ready for a later authorized attempt.
Summaries are limited to 512 UTF-8 bytes. Output fits the smaller of the live
output budget and the configured buffer threshold. Under a small budget,
summaries, paths and ancillary receipt fields are omitted and typed delivery is
marked unavailable rather than clipped. If even compact receipts cannot fit,
`fanout.output_budget_too_small` refuses before launch.
If a custom service returns oversized identities that still exceed the budget
after compaction, `fanout.receipt_budget_exceeded` reports `delivery_failed`.

With `integrate: "in_order"`, all children settle before ready candidates pass
one at a time through the existing service's `integrate`. Parent path writes and
acceptance commands keep their effective permission ceiling. Every task first
passes the parent's `invoke_subagent` permission check, including ASK approval,
before any worker launches. Each integration separately passes
`integrate_editing_worker` permission checks with the candidate ID and provenance
digest; a refusal returns `integration_refused` / `integration.permission_denied`.
These checks use the session approval broker when installed. Disjoint siblings
can both integrate through the service's checked rebase; overlapping siblings
can return `integrated`, then `stale_base`. The tool passes through
`integration.rebase` when present, including tree/path evidence on success and
`reason` on refusal.
Integration stops at the first quarantined candidate; later ready candidates
carry `fanout.halted_after_uncertain` and remain available for inspection.

Shared assembly omits the tool without the opt-in, service, admitted
`invoke_subagent`, local workspace, unrestricted effects, permitted tool,
nonempty allowlist (when configured), and another delegation level. Explicit
denial of `invoke_subagent` or `integrate_editing_worker`, removal and readonly
mode also omit it. Direct calls recheck local environment
and effective permissions. Busy runners, oversized batches, disallowed profiles,
depth, shared launch limits and deadlines refuse the whole batch. An already
exhausted run-tree spend gate returns `spend.exhausted` before launch, with `cause`
set to `tokens`, `dollars` or `cost_unknown`; the last means a dollar-only cap
cannot be enforced with unknown costs. The token precheck refuses when settled
plus reserved tokens equal the cap, even though a zero-token reservation could
still be admitted. Each child model call still
reserves and settles on that shared gate. Children never receive this tool.

An escaped ordinary child exception yields `worker.batch_failed`, after live
siblings quarantine; nothing is integrated. Cancellation propagates after worker
settlement. Inspect retained ownership with `garuda sessions show SESSION --json`.
The shared approval broker presents asks one at a time in FIFO order and
attributes worker asks to their candidate IDs. In-order integration asks carry
the parent identity. CLI and dashboard exposure remains deferred. Permission
checks are guardrails, not a sandbox. This feature makes no speed, cost or quality claim.

### Measure editing fan-out offline

Run this development script from a source checkout in a dedicated process. It
substitutes Docker dispatch and process identity with process-wide patches; never
import it into a process doing real agent work.

Compare sequential fresh-base batches with four concurrent scripted workers using
the [deterministic outcome/time/cost and conflict measurement](../evaluation/index.md#deterministic-editing-worker-fan-out), with no provider spend or speed claim:

```bash
python scripts/measure_editing_fanout.py --delay 0.05 --out editing-fanout.json
```

### Inspect and resolve retained editing workers

```bash
garuda sessions show SESSION --json
garuda sessions cleanup-workers SESSION
garuda sessions discard-worker SESSION CANDIDATE_ID
```

`ownership.editing_workers` lists this parent's worker IDs, repository paths,
state, cleanup evidence and repository retention, with the inspected storage
root. The Ownership section on the run's page in the dashboard, under **Details**, shows the same inventory.
Inspection returns at most 128 receipts belonging to this session and reads at
most 64 KiB per receipt, takes no locks, runs no Git and changes nothing. Valid
receipts of other sessions do not consume this session's bound. Discovery visits
the shared store to attribute receipts, so its total work scales with that store.
Unreadable non-empty entries or a bounded session inventory report incomplete
coverage and unknown omitted counts, never an empty inventory.

Receipt-less empty directories and unpublished admission metadata are reported
in `orphans` instead of making coverage unavailable; the next cleanup removes
them. Non-empty directories with unknown data remain retained. The worker store
and its entries are created owner-only (`0700`) regardless of umask. Readers
require privacy at that root and its entries, so a group-writable ancestor such
as your home does not refuse it. Symlinked or foreign-owned ancestors still
refuse inspection; errors name the refused ancestor. A non-private worker root
or receipt directory is also named in the error.

`cleanup-workers` attempts conservative cleanup after parent ownership has been
released and returns the inventory; retained entries are not cleanup successes.
Automatic cleanup also runs inside the admitted local service under its own
parent lease. It requires durable child settlement, readable released worker
lease/capacity records, matching repository identity and no unintegrated or
additional data. HEAD/index changes, extra refs/reflogs and untracked or ignored files
prevent removal. Proved removal renames the repository aside before deleting it,
so a failure resumes without re-proving content. Receipts and candidate patches
for retained workers remain as audit evidence; fully retired receipt directories
are compacted by a later cleanup run (never the run that retired them), keeping
retired receipts from permanently filling the inventory limit. For example:

```bash
garuda sessions cleanup-workers SESSION  # retire eligible settled repositories
garuda sessions cleanup-workers SESSION  # prune receipts retired by the earlier run
garuda sessions show SESSION --json      # inspect retained workers and removable orphans
```

`discard-worker` explicitly discards the repository's changes for the exact
candidate ID. It requires released parent ownership and re-proves all worker
ownership and settlement checks. It refuses foreign sessions, linked/replaced
repositories and retained or unknown ownership; it never removes the user
workspace. Discard is a content decision, not permission to override uncertain
process cleanup. Dead owners and expired heartbeats do not prove descendants
stopped. Crash/cancellation workers with unproved descendants and older receipts
without complete ownership evidence remain retained for supervised recovery.
The CLI and session view inspect the standard global worker root. Callers using
an explicit programmatic `root` inspect and resolve that store with
`workers.repositories.inventory(session_id)`, `recover(session_id)` and
`discard(session_id, candidate_id)`; custom locations are not auto-discovered.
Keep the global ownership-store locations stable. Non-local editing workspaces
and model-driven concurrent editing fan-out remain unsupported.

## Move runtime limits into garuda.yaml

**Use it when** your trusted runtimes and `capacity` limits still live in
`~/.agent/settings.yaml`.

```bash
garuda config migrate          # preview
garuda config migrate --write  # write it, keeping a backup
```

```text title="What you should see"
[garuda] would write ~/.agent/garuda.yaml:
  + harnesses.native.max_parallel: 2
  + harnesses.claude.max_parallel: 1
[garuda] preview only; run with --write to apply (settings.yaml is not changed)
```

**What happens**

- This copies the trusted runtimes and `capacity` limits from
  `~/.agent/settings.yaml` into your `garuda.yaml`.
- It never removes anything from `settings.yaml`, and running it twice changes
  nothing.

## Next steps

<div class="grid cards" markdown>

-   :material-robot-outline: **Level 6 · Automate**

    ---

    Drive Garuda from scripts, CI and your own programs.

    [:octicons-arrow-right-24: Open Level 6](automate.md)

-   :material-rocket-launch: **Your first flow**

    ---

    Run a plan → build → review flow line by line.

    [:octicons-arrow-right-24: Start](../workflows/first-flow.md)

-   :material-account-group: **Codex and Claude together**

    ---

    Cross-vendor flows on two real projects, with results.

    [:octicons-arrow-right-24: Worked example](codex-and-claude.md)

-   :material-file-cog-outline: **Workflow configuration**

    ---

    Every `garuda.yaml` key.

    [:octicons-arrow-right-24: Reference](../workflows/configuration.md)

</div>
