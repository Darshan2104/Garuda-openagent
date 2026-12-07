# Run workflows from Python

`garuda.sdk` has **no Python API for flows today**: there is no class or
function in the SDK that starts, watches or resumes a `garuda.yaml` flow (this
is tracked in [issue #996](https://github.com/Darshan2104/Garuda-openagent/issues/996)).
The supported way to run a flow from Python is to call the `garuda` CLI with
`subprocess` and read its JSON. This page gives a complete helper for that,
and shows the SDK-only alternative of chaining runs yourself.

## When to use it

- Your Python program should start a flow such as `plan-build-review`, wait
  for it and act on the result.
- You need typed review between steps, acceptance checks or resume after a
  stop: things a flow gives you and a chain of SDK calls does not.

## Quick example

```python
import subprocess

done = subprocess.run(
    ["garuda", "flow", "run", "plan-build-review", "-t", "Add bounded retry handling"],
    capture_output=True, text=True,
)
print(done.returncode, done.stdout.splitlines()[-1] if done.stdout else done.stderr)
```

## What the CLI gives you

| Command | Output a program reads |
|---|---|
| `garuda flow run NAME -t "…"` | stderr: `[garuda] flow FLOW_ID started (watch: garuda flow show FLOW_ID)` as soon as the flow is admitted. stdout: `[garuda] …` progress lines, then **one JSON object as the last line** |
| `garuda flow resume FLOW_ID` | The same as `flow run` |
| `garuda flow show FLOW_ID --json` | The whole trajectory as one JSON document |
| `garuda flow show --json` | This project's recent flows: `{"flows": [...]}` |
| `garuda flow export FLOW_ID --out FILE` | The trajectory and every step's harness events as JSONL (`--out -` for stdout) |

`garuda flow run` has no `--json` flag; the last stdout line is always JSON
when the flow started. Exit codes:

| Exit | Meaning | Last stdout line |
|---|---|---|
| `0` | Completed | `{"flow_session": "…", "state": "completed"}` |
| `3` | Stopped; may be resumable | `{"flow_session": "…", "state": "stopped", "code": "flow.step_failed"}` |
| `2` | Refused before the first step (unknown flow, bad config, busy workspace): `Error: CODE: message` on stderr | none |
| `1` | Empty task (`task.missing`) | none |
| `143` | Terminated by SIGTERM (`flow.interrupted`) | usually none |

### The trajectory (`flow show FLOW_ID --json`)

Top-level fields, read from `garuda/flows/trajectory.py`:

| Field | Meaning |
|---|---|
| `schema`, `version` | `"garuda.flow-trajectory"`, `1` |
| `flow_session`, `name`, `task`, `workspace`, `created_at`, `updated_at` | Identity |
| `state` | `queued`, `running`, `completed`, `stopped`, `interrupted` or `quarantined` |
| `declared_steps` | Step ids in order |
| `stop` | `null`, or `{code, step, message, cause, limit}` for a stopped flow. `limit` (`resets_at`, `rate_limit_type`) is set for a usage-limit stop |
| `review` | The review outcome, or `null`. A review is advice, not verification |
| `verification` | `{status, checks, …}`: `status` is `unavailable` without `--check` |
| `quota_recovery` | The [scheduled recovery](../features/scheduled-recovery.md) state, or `null` |
| `attempts` | One entry per step attempt, in launch order |
| `journal`, `edges`, `coverage` | The engine's journal, the artifacts passed between steps, and how complete the records are |
| `summary` | `attempts`, `steps`, `review_rounds`, `timed_attempts`, `duration_ms`, `reported_cost_usd`, `verification`, `checks`, `measure` |
| `live` | What a running or paused step is doing now, or `null` |
| `checkpoints` | Worktree flows only: the numbered checkpoints |

Each entry in `attempts` has `step`, `attempt`, `role`, `runtime`, `model`,
`model_source`, `session_id`, `status`, `success`, `started_at`,
`finished_at`, `duration_ms`, `inputs`, `outputs`, `stop`, `pause` and
`session` (the step session's own record, including `usage` and `error`).

## A complete helper

Save this as `garuda_flows.py`. It starts or resumes a flow, reports the flow
id as soon as Garuda admits it, waits, and returns the parsed result. A
refusal raises `FlowRefused` with the error code.

```python
"""Run garuda.yaml flows from Python through the garuda CLI."""

import json
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, field

# The command that runs Garuda. Set GARUDA_BIN to use another one,
# for example "python -m garuda.interfaces.main".
GARUDA = shlex.split(os.environ.get("GARUDA_BIN", "garuda"))
STARTED = re.compile(r"\[garuda\] flow (\S+) started")
ERROR = re.compile(r"^Error: ([a-z_]+(?:\.[a-z_]+)+)")


class FlowRefused(RuntimeError):
    """The flow did not start or resume; `code` is the typed error code."""

    def __init__(self, code, message, exit_status):
        super().__init__(message)
        self.code = code
        self.exit_status = exit_status


@dataclass
class FlowOutcome:
    flow_session: str
    state: str                # "completed" or "stopped"
    code: str | None          # the stop code when state is "stopped"
    exit_status: int          # 0 completed, 3 stopped, 143 terminated
    progress: list[str] = field(default_factory=list)


def _refusal(stderr_lines, exit_status):
    for line in stderr_lines:
        match = ERROR.match(line)
        if match:
            return FlowRefused(match.group(1), line, exit_status)
    return FlowRefused(None, "\n".join(stderr_lines) or f"exit {exit_status}", exit_status)


def _flow_command(args, on_started=None):
    """Run `garuda flow run|resume`, reporting the flow id as soon as it is admitted."""
    with tempfile.TemporaryFile("w+") as stdout:
        process = subprocess.Popen([*GARUDA, *args], stdout=stdout,
                                   stderr=subprocess.PIPE, text=True)
        flow_session, stderr_lines = None, []
        for line in process.stderr:
            line = line.rstrip("\n")
            match = STARTED.search(line)
            if match and flow_session is None:
                flow_session = match.group(1)
                if on_started is not None:
                    on_started(flow_session)
            else:
                stderr_lines.append(line)
        exit_status = process.wait()
        stdout.seek(0)
        lines = stdout.read().splitlines()
    # The last stdout line is the result: {"flow_session": ..., "state": ..., "code": ...}.
    result = next((json.loads(line) for line in reversed(lines) if line.startswith("{")), None)
    if result is None:
        raise _refusal(stderr_lines, exit_status)
    return FlowOutcome(result["flow_session"], result["state"], result.get("code"),
                       exit_status, [line for line in lines if line.startswith("[garuda]")])


def run_flow(name, task, *, workspace=".", checks=(), on_started=None):
    """Start a flow and wait for it to complete or stop."""
    args = ["flow", "run", name, "-t", task, "--workspace", workspace]
    for check in checks:
        args += ["--check", check]
    return _flow_command(args, on_started)


def resume_flow(flow_session, *, workspace=".", on_started=None):
    """Continue a stopped flow after its last receipted step."""
    return _flow_command(["flow", "resume", flow_session, "--workspace", workspace], on_started)


def show_flow(flow_session, *, workspace="."):
    """The flow's whole trajectory, as `garuda flow show FLOW --json` prints it."""
    shown = subprocess.run([*GARUDA, "flow", "show", flow_session, "--json",
                            "--workspace", workspace], capture_output=True, text=True)
    if shown.returncode != 0:
        raise _refusal(shown.stderr.splitlines(), shown.returncode)
    return json.loads(shown.stdout)
```

Use it:

```python
import sys

from garuda_flows import FlowRefused, resume_flow, run_flow, show_flow

workspace = sys.argv[1] if len(sys.argv) > 1 else "."
flow_name = sys.argv[2] if len(sys.argv) > 2 else "plan-build-review"
try:
    outcome = run_flow(flow_name, "Add bounded retry handling", workspace=workspace,
                       on_started=lambda flow_id: print("started", flow_id))
except FlowRefused as refused:
    sys.exit(f"not started: {refused.code}: {refused}")

if outcome.state == "stopped":
    print("stopped:", outcome.code)
    if outcome.code == "flow.quota_wait":
        print("a usage limit stopped it; resume after the reset")
    else:
        try:
            outcome = resume_flow(outcome.flow_session, workspace=workspace)
        except FlowRefused as refused:
            print("cannot resume:", refused.code)

trajectory = show_flow(outcome.flow_session, workspace=workspace)
print(trajectory["name"], trajectory["state"])
for attempt in trajectory["attempts"]:
    print(f'  {attempt["step"]} #{attempt["attempt"]}: {attempt["status"]} '
          f'on {attempt["runtime"]} ({attempt["duration_ms"]} ms)')
if trajectory["stop"]:
    print("  stop:", trajectory["stop"]["code"], trajectory["stop"]["message"])
print("verification:", trajectory["verification"]["status"])
```

Run against a one-step flow, it printed:

```text
started 4fa635bb-e5c1-4640-a343-a20ef221f71f
one-step completed
  build #1: done on fakea (609 ms)
verification: unavailable
```

and for a step that failed, after one resume:

```text
started a221527f-454e-4c6d-b84c-9a5ab8ff2433
stopped: flow.step_failed
one-step stopped
  build #1: stopped on fakea (416 ms)
  build #2: stopped on fakea (499 ms)
  stop: flow.step_failed flow.step_failed: step build did not complete: agent error -32603: synthetic internal failure
verification: unavailable
```

Notes on the helper:

- `run_flow` blocks until the flow ends. To watch while it runs, pass
  `on_started` and call `show_flow` from another thread or process; `live` in
  the trajectory shows the running step.
- `flow.quota_wait` means a Claude Code usage limit; `garuda flow resume`
  refuses until the reported reset. Let
  [scheduled recovery](../features/scheduled-recovery.md) continue it, or
  resume later.
- A resume never replays a step that already has a receipt. Some stops cannot
  be resumed (a checked flow resumes only from certain step stops); `resume_flow` then
  raises `FlowRefused` with the code.
- Steps run on the harnesses their roles name, with your `garuda.yaml` roles,
  exactly as from a terminal.

## The SDK-only alternative: chain runs yourself

Without a flow you can call `SoftwareAgent` several times and pass each
answer on:

```python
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
| `--check` acceptance checks bound to the candidate | Run tests yourself |
| One flow session with receipts; `flow show`, `flow export`, dashboard | Separate unrelated sessions |
| `garuda flow resume` without replaying finished steps; scheduled quota recovery | Start over |
| Exact model and effort per role from `garuda.yaml` | Native model per call, or the harness default |
| Worktree isolation and checkpoints | Your own Git handling |

## Limits and gotchas

- Do not import Garuda's internal flow classes (for example from
  `garuda.flows`) as an API. They change without notice; the CLI output above
  is the stable surface.
- Reading stderr line by line, as the helper does, keeps the child from
  blocking; stdout goes to a temporary file for the same reason.
- `--check` on a flow works on Linux only.

## See also

- [Multi-agent workflows](../workflows/index.md), [Defining flows](../workflows/defining-flows.md).
- [Run, watch and resume flows](../workflows/run-watch-resume.md), [Recovery after a stop](../workflows/recovery.md).
- [CI and scripts](../features/ci-and-scripts.md).
- [CLI reference: `garuda flow run`](../reference/cli.md#garuda-flow-run) and
  [`garuda flow show`](../reference/cli.md#garuda-flow-show).
