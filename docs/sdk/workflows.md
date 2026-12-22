# Run workflows from Python

`garuda.sdk.Flows` starts, follows, reads and resumes the flows in a `garuda.yaml` from Python, the same way `garuda flow run`, `garuda flow show` and `garuda flow resume` do from a terminal.

It calls the same flow service and the same session store as the CLI, so a
flow you start from Python is an ordinary flow session: `garuda flow show` and
`garuda flow resume` see it, the dashboard lists it, and a flow the CLI
started can be read and resumed from Python.

```mermaid
flowchart LR
  program["Your Python program"] -->|"flows.start(name, task)"| run["FlowRun<br/>(flow_id is known)"]
  run -->|"run.events()"| events["FlowEvent<br/>started, step_started,<br/>step_finished, paused, finished"]
  run -->|"await run.wait()"| result["FlowResult<br/>state, steps, stop"]
  result -->|"stop is resumable"| resume["flows.resume(flow_id)"]
  resume --> run
  click run "#following-a-run" "Following a run"
  click events "#following-a-run" "Following a run"
  click result "#the-result" "The result"
  click resume "#resume-a-stopped-flow" "Resume a stopped flow"
```

## Before you start

- Garuda installed in the Python environment your program runs in; see the
  [SDK overview](index.md#before-you-start).
- A `garuda.yaml` that defines the roles the flow names. `garuda flow list`
  shows the flows you can run and `garuda config check` validates the file;
  [Your first flow](../workflows/first-flow.md) walks through it.
- What each role's harness needs: a native role needs a provider API key or a
  local model; a Claude Code or Codex role needs that harness installed and
  logged in, and no API key.

## Quick example

Use this when your program should run a whole flow and act on how it ended.

```python title="run_flow.py"
import asyncio

from garuda.sdk import Flows


async def main():
    flows = Flows(".")  # the project here, as `garuda flow run --workspace .` finds it
    result = await flows.run("plan-build-review", "Add bounded retry handling",
                             on_event=lambda event: print(event.kind, event.step or ""))
    print(result.flow_id, result.state, result.stop.code if result.stop else "")


asyncio.run(main())
```

It prints one line per event as the flow runs, then the flow id, the state
(`completed` or `stopped`) and the stop code if it stopped.

Steps run on the harnesses their roles name, with your `garuda.yaml` roles,
exactly as from a terminal. A native role needs a provider API key or a local
model; a Claude Code or Codex role needs that harness installed and logged in.

## When to use it

- Your Python program should start a flow such as `plan-build-review`, wait
  for it and act on the result.
- You need typed review between steps, acceptance checks or resume after a
  stop: things a flow gives you and a chain of SDK calls does not.

## The API

```python
from garuda.sdk import (
    FlowConfigInvalid, FlowEvent, FlowNotFound, FlowNotResumable, FlowRefused,
    FlowResult, FlowRun, Flows, FlowStep, FlowStop, FlowSummary,
)
```

| Call | What it does | CLI equivalent |
|---|---|---|
| `Flows(workspace=".", *, store=None)` | The flows of one project: a directory (its project is discovered as the CLI does) or the path of the project's `garuda.yaml` | `--workspace` |
| `await flows.start(name, task, *, checks=(), isolation=None, on_event=None)` | Start a flow; returns a `FlowRun` as soon as the flow is admitted, before its first step | `garuda flow run NAME -t TASK [--check C] [--isolation I]` |
| `await flows.run(name, task, *, checks=(), isolation=None, on_event=None)` | `start`, then wait: returns the `FlowResult` | the same, waiting for the last line |
| `await flows.resume(flow_id, *, on_event=None)` | Continue a stopped flow after its last receipted step; returns a `FlowRun` | `garuda flow resume FLOW` |
| `flows.get(flow_id)` | The flow's recorded `FlowResult`, also while it runs | `garuda flow show FLOW` |
| `flows.trajectory(flow_id)` | The whole trajectory as a `dict` | `garuda flow show FLOW --json` |
| `flows.list_flows(limit=20)` | This project's recent flows, newest first, as `FlowSummary` rows | `garuda flow show --json` |

`flow_id` can be a full id, a unique prefix, a session name or `latest`, as
for the CLI. `checks` are acceptance checks (Linux only); `isolation` is
`shared` or `worktree` and defaults to the flow's own setting.

### Following a run

A `FlowRun` has:

| Member | Meaning |
|---|---|
| `flow_id` | The flow session id, set before `start` or `resume` returns |
| `async for event in run.events()` | Every `FlowEvent` of this run from its start, then new ones until it ends |
| `await run.wait()` | The `FlowResult` once the flow completes or stops |
| `run.done` | Whether the flow has ended |
| `run.cancel()` | Cancel the flow; the engine records it as interrupted, as SIGTERM does for the CLI. If the running step's processes are proved gone, it records a resumable `flow.interrupted` stop; otherwise the step is quarantined |

`on_event` gets the same events as they happen; it can be a plain function or
an `async` one. An `async` callback is awaited one event at a time, in event
order, and `run.wait()` (so `flows.run()`) returns only after it has been given
`finished`: a slow async callback delays the result, not the flow. A callback
that raises is detached and the flow continues.
Events are read from the flow's journal while it runs:

| `event.kind` | Fields set |
|---|---|
| `started` | `flow_id` (once per run) |
| `step_started` | `step`, `attempt`, `at` |
| `step_finished` | `step`, `attempt`, `status` (`done` or `stopped`), `code` (the stop code), `at` |
| `paused` | The flow is waiting in your process: `step`, `attempt`, `code`, `reset_at` (when it continues). `code="flow.quota_wait"`: a checked flow waits out a Claude usage limit. `code="flow.infra_wait"`: a flow with [`infra_wait`](../workflows/recovery.md#infrastructure-failures-network-provider-harness-exit) waits out a network, provider or harness-crash failure, then runs the step again |
| `finished` | `status` (`completed` or `stopped`), `code` |

The flow runs as a task on your event loop. Cancelling `wait()` cancels the
flow too, and so does cancelling `start()`, `run()` or `resume()` before it
returns (an `asyncio.wait_for` timeout, for example): no step runs afterwards,
and an admitted flow is recorded `interrupted`. A `FlowRun` you drop after
`start()` returned keeps running.

### The result

`FlowResult` is a snapshot of what the engine recorded; nothing is inferred.

| Field | Meaning |
|---|---|
| `flow_id`, `name`, `task`, `workspace` | Identity |
| `state` | `completed`, `stopped`, `running`, `interrupted`, `quarantined`, ... |
| `completed` | `True` when the flow completed |
| `stop` | `None`, or a `FlowStop(code, message, step, cause)` |
| `steps` | One `FlowStep` per step attempt, in order |
| `receipts` | The raw receipts, one per attempt |
| `review` | The review outcome, or `None`. A review is advice, not verification |
| `verification` | `{"status": ...}`: `unavailable` without checks |

Each `FlowStep` has `step`, `attempt`, `status`, `role`, `runtime`, `model`,
`session_id`, `started_at`, `finished_at`, `duration_ms`, `outputs` (the
artifact types it produced), `stop` and `receipt` (the whole receipt).

A stopped flow is a result, not an exception: read `result.stop.code`.

### The trajectory

`flows.trajectory(flow_id)` returns exactly what `garuda flow show FLOW --json`
prints. Top-level fields, from `garuda/flows/trajectory.py`:

| Field | Meaning |
|---|---|
| `schema`, `version` | `"garuda.flow-trajectory"`, `1` |
| `flow_session`, `name`, `task`, `workspace`, `created_at`, `updated_at` | Identity |
| `state` | `queued`, `running`, `completed`, `stopped`, `interrupted` or `quarantined` |
| `declared_steps` | Step ids in order |
| `stop` | `null`, or `{code, step, message, cause, limit}` for a stopped flow. `limit` (`resets_at`, `rate_limit_type`) is set for a usage-limit stop |
| `review` | The review outcome, or `null` |
| `verification` | `{status, checks, …}`: `status` is `unavailable` without checks |
| `quota_recovery` | The [scheduled recovery](../features/scheduled-recovery.md) state, or `null` |
| `attempts` | One entry per step attempt, in launch order, each with its step session's record (including `usage` and `error`) |
| `journal`, `edges`, `coverage` | The engine's journal, the artifacts passed between steps, and how complete the records are |
| `summary` | `attempts`, `steps`, `review_rounds`, `timed_attempts`, `duration_ms`, `reported_cost_usd`, `verification`, `checks`, `measure` |
| `live` | What a running or paused step is doing now, or `null` |
| `checkpoints` | Worktree flows only: the numbered checkpoints |

### Errors

Refusals raise before anything runs, with the code the CLI prints as
`Error: CODE: message` (exit 2). All are `FlowRefused` (a `RuntimeError`)
with `code` and `message`:

| Error | Codes | Raised when |
|---|---|---|
| `FlowConfigInvalid` | `config.invalid`, ..., `config.not_project_file` | The layered `garuda.yaml` is invalid, or the path given is not the project's `garuda.yaml` |
| `FlowNotFound` | `flow.session_not_found`, `flow.not_a_flow` | `get`, `trajectory` or `resume` names no flow in this project |
| `FlowNotResumable` | `flow.already_completed`, `flow.stop_not_resumable`, `flow.quarantined`, `flow.interrupted_unsettled` | `resume` of a flow that is never resumed: it completed, its stop cannot continue, or a launched step never settled (for example the flow was cancelled mid-step and the step's processes were not proved gone). Start a new flow |
| `FlowRefused` | `flow.unknown`, `flow.missing_roles`, `task.missing`, a busy workspace, ... | Anything else the CLI refuses |

`resume` can also raise a plain `FlowRefused` that is not final:
`flow.resume_quota_wait` (resume after the usage limit resets),
`flow.recovery_required` (run the `garuda runtime recover` the message names
first) or `flow.operation_managed` (a dashboard-started flow resumes only from
the dashboard). Catch `FlowRefused` around `resume` as well, after
`FlowNotResumable`. A `flow.interrupted_unsettled` that names a step process
still running says to wait for it to exit and resume again; every other
`FlowNotResumable` means start a new flow.

A workspace that does not exist raises `WorkspaceMissing` or
`WorkspaceNotDirectory`, as for `SoftwareAgent`.

`garuda flow resume` on a completed flow reports it completed and runs
nothing; `Flows.resume` raises `FlowNotResumable` instead, so a program
notices.

This script triggers two refusals without starting any agent; use the same
`except` clauses around your own calls:

```python title="refusals.py"
import asyncio

from garuda.sdk import FlowNotFound, FlowRefused, Flows


async def main():
    flows = Flows(".")
    try:
        await flows.start("plan-build-review", "   ")
    except FlowRefused as refused:
        print(type(refused).__name__, refused.code, "|", refused.message)
    try:
        flows.get("latest")
    except FlowNotFound as refused:
        print(type(refused).__name__, refused.code, "|", refused.message)


asyncio.run(main())
```

```text title="What you should see"
FlowRefused task.missing | provide a non-empty task
FlowNotFound flow.session_not_found | no such flow session 'latest'
```

(The second line appears in a project that has no flow sessions yet.)

### Resume a stopped flow

A stopped flow is a result with `result.stop` set. Use `flows.resume` to
continue it after its last receipted step; finished steps are never run again.
Catch `FlowNotResumable` first (start a new flow), then `FlowRefused` (act or
wait as the message says, then resume again):

```python title="resume_flow.py"
import asyncio
import sys

from garuda.sdk import FlowNotResumable, FlowRefused, Flows


async def main(flow_id: str) -> int:
    flows = Flows(".")
    try:
        run = await flows.resume(flow_id)
    except FlowNotResumable as refused:
        print("start a new flow:", refused.code)
        return 2
    except FlowRefused as refused:
        print("not resumed yet:", refused.code, refused.message)
        return 2
    result = await run.wait()
    print(result.state, result.stop.code if result.stop else "")
    return 0 if result.completed else 3


sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "latest")))
```

Run it as `python resume_flow.py FLOW_ID` (or with no argument for the
project's latest flow). It prints the flow's state after the resume, or why it
was not resumed.

## A complete program

Use this as a template for a script that starts a flow, shows progress,
resumes once after a stop and reports every step.

```python title="flow_program.py"
import asyncio
import sys

from garuda.sdk import FlowNotResumable, FlowRefused, Flows


async def main(workspace: str, flow_name: str) -> int:
    flows = Flows(workspace)
    try:
        run = await flows.start(flow_name, "Add bounded retry handling")
    except FlowRefused as refused:
        sys.exit(f"not started: {refused.code}: {refused.message}")
    print("started", run.flow_id, "(watch: garuda flow show", run.flow_id + ")")
    async for event in run.events():
        if event.kind == "step_finished":
            print(f"  {event.step} #{event.attempt}: {event.status}")
    result = await run.wait()

    if result.stop is not None:
        print("stopped:", result.stop.code)
        if result.stop.code == "flow.quota_wait":
            print("a usage limit stopped it; resume after the reset")
        else:
            try:
                result = await (await flows.resume(result.flow_id)).wait()
            except FlowNotResumable as refused:
                print("never resumed; start a new flow:", refused.code)
            except FlowRefused as refused:
                print("not resumed yet:", refused.code, refused.message)

    print(result.name, result.state)
    for step in result.steps:
        print(f"  {step.step} #{step.attempt}: {step.status} on {step.runtime} "
              f"({step.duration_ms} ms)")
    if result.stop:
        print("  stop:", result.stop.code, result.stop.message)
    print("verification:", result.verification["status"])
    return 0 if result.completed else 3


workspace = sys.argv[1] if len(sys.argv) > 1 else "."
flow_name = sys.argv[2] if len(sys.argv) > 2 else "plan-build-review"
sys.exit(asyncio.run(main(workspace, flow_name)))
```

Run against a two-step flow `pb` whose `build` step failed once (with a
scripted harness, hence the short timings), it printed:

```text title="What you should see"
started 3132f087-6d4c-4243-9eb2-68e620aeb94c (watch: garuda flow show 3132f087-6d4c-4243-9eb2-68e620aeb94c)
  plan #1: done
  build #1: stopped
stopped: flow.step_failed
pb completed
  plan #1: done on native (45 ms)
  build #1: stopped on native (17 ms)
  build #2: done on native (13 ms)
verification: unavailable
```

Notes:

- A resume never replays a step that already has a receipt. Its events cover
  only the attempts that run in this resume.
- `flow.quota_wait` means a Claude Code usage limit stopped a flow without
  checks; resuming refuses until the reported reset. Let
  [scheduled recovery](../features/scheduled-recovery.md) continue it, or
  resume later. A checked flow waits out the limit in your process, as
  `garuda flow run` does, and sends a `paused` event.
- `flows.get(flow_id)` and `flows.trajectory(flow_id)` only read; call them
  from another task or process to watch a flow while it runs.

## From the CLI instead

The CLI route still works and stays stable, for a program that is not in
Python or should not import Garuda: `garuda flow run NAME -t "…"` prints
`[garuda] flow FLOW_ID started` on stderr as soon as the flow is admitted and
one JSON object (`{"flow_session": …, "state": …, "code": …}`) as the last
stdout line, with exit `0` completed, `3` stopped and `2` refused;
`garuda flow show FLOW --json` prints the trajectory and
`garuda flow show --json` lists recent flows. See the
[CLI reference](../reference/cli.md#garuda-flow-run).

## The SDK-only alternative: chain runs yourself

Without a flow you can call `SoftwareAgent` several times and pass each
answer on. Use this for a quick experiment; use a flow when the result
matters:

```python title="chain.py"
import asyncio

from garuda.sdk import SoftwareAgent


async def plan_build_review(task: str) -> str:
    plan = await SoftwareAgent(workspace=".", agent="plan", mode="readonly").run(
        f"Plan this change. Do not edit files.\n\n{task}")
    build = await SoftwareAgent(workspace=".").run(
        f"Implement this plan.\n\nTask: {task}\n\nPlan:\n{plan.final_message}")
    review = await SoftwareAgent(workspace=".", agent="reviewer", mode="readonly").run(
        f"Review the uncommitted changes for this task: {task}")
    return review.final_message


print(asyncio.run(plan_build_review("Add bounded retry handling")))
```

Each call can use a different `runtime=` too. What you lose compared with a
flow:

| A flow gives you | A chain of SDK runs |
|---|---|
| Typed artifacts between steps (`plan`, `patch`, `review`) with digests | Plain text you pass on yourself |
| Frozen review packets: the reviewer sees the exact candidate diff | The reviewer reads whatever is in the workspace |
| Review rounds: the coder gets another round when changes are requested | You write the loop |
| `checks=` acceptance checks bound to the candidate | Run tests yourself |
| One flow session with receipts; `flow show`, `flow export`, dashboard | Separate unrelated sessions |
| `Flows.resume` without replaying finished steps; scheduled quota recovery | Start over |
| Exact model and effort per role from `garuda.yaml` | Native model per call, or the harness default |
| Worktree isolation and checkpoints | Your own Git handling |

## Limits and gotchas

!!! warning "Import from `garuda.sdk` only"
    Use the names exported by `garuda.sdk`. The flow engine's own classes (in
    `garuda.flows`) are internal and change without notice.

- Events come from polling the flow's journal about five times a second, so a
  very short step can show its `step_started` and `step_finished` together.
- `checks=` works on Linux only, as `--check` does.
- A flow started from the dashboard is resumed only by the dashboard;
  `resume` raises `FlowRefused` with `flow.operation_managed`.

## Next steps

<div class="grid cards" markdown>

-   :material-file-tree-outline: **Define your own flow**

    ---

    Roles, steps, review rounds and checks in `garuda.yaml`.

    [:octicons-arrow-right-24: Defining flows](../workflows/defining-flows.md)

-   :material-play-pause: **Run, watch and resume flows**

    ---

    The same operations from the terminal and the dashboard.

    [:octicons-arrow-right-24: Run, watch and resume](../workflows/run-watch-resume.md)

-   :material-backup-restore: **Recovery after a stop**

    ---

    What each stop code means and what to do about it.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

-   :material-cog-transfer-outline: **How a flow runs**

    ---

    The journal, receipts and resume, step by step.

    [:octicons-arrow-right-24: How a flow runs](../how-it-works/flow-engine.md)

</div>

Also: [Multi-agent workflows](../workflows/index.md), [CI and scripts](../features/ci-and-scripts.md), [CLI reference: `garuda flow run`](../reference/cli.md#garuda-flow-run) and [`garuda flow show`](../reference/cli.md#garuda-flow-show).
