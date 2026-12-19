# SDK examples

A gallery of complete programs you can copy: each has when to use it, the whole script and the result to expect.

## Before you start

- Garuda installed in the active virtual environment; see the
  [SDK overview](index.md#before-you-start).
- A Git checkout to run in.
- For the native examples: a provider API key (for example
  `OPENROUTER_API_KEY`) or a
  [local model alias](../harness/models.md#use-a-local-model).
- For the harness examples: Claude Code or Codex installed and logged in.

## The gallery

| Example | Runs on | Shows |
|---|---|---|
| [One task](#one-task) | Native | `SoftwareAgent.run` and the result |
| [Stream the answer](#stream-the-answer) | Native | `on_delta` |
| [Read-only review with JSON output](#read-only-review-with-json-output) | Native | An output schema and `result.output` |
| [Multi-turn conversation](#multi-turn-conversation) | Native | `Conversation`, an approval handler, two turns, `close()` |
| [Custom tool](#custom-tool) | Native | `register_tool` |
| [Run Claude Code or Codex](#run-claude-code-or-codex) | Harness | `runtime=`, approvals in a conversation |
| [Start a flow](#start-a-flow) | Flow roles | `Flows.start`, `wait()` and `trajectory()` |
| [Follow a flow step by step](#follow-a-flow-step-by-step) | Flow roles | `run.events()` and the per-step result |

## One task

**When to use it:** you want one answer about a repository and an exit code a
script can test.

```python title="one_task.py"
import asyncio
import sys

from garuda.sdk import SoftwareAgent


async def main() -> int:
    agent = SoftwareAgent(workspace=".", mode="readonly")
    result = await agent.run("Explain how configuration is loaded in this project")
    print(result.final_message)
    print(f"session {result.metadata['session_id']}, {result.turns} turns, usage {result.metadata['usage']}")
    return 0 if result.success else 1


sys.exit(asyncio.run(main()))
```

**Expected result:** the explanation, then one line with the session id, the
turn count and the token usage. The exit code is `0` when the run finished and
`1` when it did not.

## Stream the answer

**When to use it:** a person is watching, and should see the answer as it is
written instead of waiting for the end.

```python title="stream.py"
import asyncio

from garuda.sdk import SoftwareAgent


def show(delta):
    if delta.kind == "text":
        print(delta.text, end="", flush=True)
    elif delta.kind == "discard":
        print("\n[stream discarded; the final answer follows]")


async def main():
    agent = SoftwareAgent(workspace=".", mode="readonly")
    result = await agent.run("Summarize this repository in five bullet points", on_delta=show)
    print("\n---\n" + result.final_message)


asyncio.run(main())
```

**Expected result:** the text appears fragment by fragment, then a `---` line
and the assembled final answer. See
[Live model deltas](events-and-errors.md#live-model-deltas).

## Read-only review with JSON output

**When to use it:** another program will read the review, so it must be JSON
of a known shape.

Create the agent definition and its schema in the repository:

```yaml title=".agent/agents/change-review.yaml"
version: 1
extends: garuda/reviewer
description: Review uncommitted changes and report findings as JSON
output:
  schema: schemas/change-review.json
```

```json title=".agent/agents/schemas/change-review.json"
{
  "type": "object",
  "required": ["verdict", "findings"],
  "additionalProperties": false,
  "properties": {
    "verdict": {"type": "string", "enum": ["approve", "request_changes"]},
    "findings": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["file", "problem"],
        "additionalProperties": false,
        "properties": {"file": {"type": "string"}, "problem": {"type": "string"}}
      }
    }
  }
}
```

Then:

```python title="change_review.py"
import asyncio
import json

from garuda.sdk import AgentSpec, SoftwareAgent


async def main():
    spec = AgentSpec.load("change-review", workspace=".").narrow(
        permissions={"mode": "readonly"}, limits={"max_turns": 25})
    result = await SoftwareAgent(workspace=".", agent=spec).run(
        "Review the uncommitted changes (git diff) for bugs")
    if result.output is None:
        print("no valid output:", result.metadata.get("error_code"), result.final_message)
        return
    print(json.dumps(result.output, indent=2))


asyncio.run(main())
```

**Expected result:** a JSON object with `verdict` (`approve` or
`request_changes`) and a `findings` list, or a `no valid output:` line with the
error code. `result.output` is the value after schema validation, or `None`. A
valid shape does not make the findings true; treat them as a review.

## Multi-turn conversation

**When to use it:** the second task depends on the first answer, and the agent
may run the tests but nothing else in the shell.

```python title="conversation.py"
import asyncio

from garuda.sdk import Conversation


async def approve(action: str) -> bool:
    print("[approval]", action)
    return action.startswith("bash(") and "pytest" in action


async def main():
    conversation = Conversation(workspace=".", approval_handler=approve)
    try:
        first = await conversation.run("Find the slowest test in tests/ and say why it is slow")
        print("turn 1:", first.final_message)
        second = await conversation.run("Make it faster without changing what it checks")
        print("turn 2:", second.final_message)
        print("session:", second.metadata["session_id"])
    finally:
        await conversation.close()


asyncio.run(main())
```

**Expected result:** an `[approval]` line for each action the agent asks for,
the two answers, then the session id (the same for both turns).

`approve` allows only shell commands that run pytest; every other ask is
denied. `SoftwareAgent(...).conversation()` works too, but takes no approval
handler, so all asks are denied there.

## Custom tool

**When to use it:** the agent needs something no built-in tool gives it, here
the recent Git history as a compact list.

```python title="git_log_tool.py"
import asyncio
import subprocess

from garuda.sdk import SoftwareAgent
from garuda.tools.protocol import ToolEffect
from garuda.types import ToolResult


class GitLogTool:
    name = "recent_commits"
    description = "List the most recent commit subjects in the workspace's Git history."
    effect = ToolEffect.READ_ONLY
    parameters = {
        "type": "object",
        "properties": {"count": {"type": "integer", "minimum": 1, "maximum": 50}},
        "required": ["count"],
    }

    def __init__(self, workspace: str):
        self.workspace = workspace

    async def execute(self, arguments, env, ctx):
        done = await asyncio.to_thread(
            subprocess.run,
            ["git", "log", f"-{int(arguments['count'])}", "--format=%h %s"],
            cwd=self.workspace, capture_output=True, text=True,
        )
        if done.returncode != 0:
            return ToolResult(tool_call_id="", content=done.stderr.strip(), is_error=True)
        return ToolResult(tool_call_id="", content=done.stdout)


async def main():
    agent = SoftwareAgent(workspace=".", mode="readonly")
    agent.register_tool(GitLogTool("."))
    result = await agent.run("Use recent_commits to summarize the last 10 commits in two sentences")
    print(result.final_message)


asyncio.run(main())
```

**Expected result:** a two-sentence summary of the last ten commits, which the
agent wrote after calling `recent_commits`.

!!! warning "The tool runs on the host"
    The tool runs on the host with your permissions, outside the agent's
    workspace backend. Keep it read-only, or set `effect` honestly.

## Run Claude Code or Codex

**When to use it:** you have a Claude Code or Codex subscription and no
provider API key.

The repository ships this as
[`examples/python-sdk/run_agent.py`](https://github.com/Darshan2104/Garuda-openagent/blob/main/examples/python-sdk/run_agent.py):
one task with `SoftwareAgent`, then a two-turn `Conversation` that answers
approval requests in code.

```python title="examples/python-sdk/run_agent.py"
import argparse
import asyncio

from garuda.sdk import Conversation, SoftwareAgent


async def answer_approval(action: str) -> bool:
    """Called for each approval the harness asks for in the conversation."""
    print(f"[approval] denied: {action}")
    return False


async def main() -> None:
    parser = argparse.ArgumentParser(description="Drive a harness from Python")
    parser.add_argument("--workspace", default=".", help="Git checkout to work in")
    parser.add_argument("--runtime", default="claude", help="harness runtime id")
    args = parser.parse_args()

    agent = SoftwareAgent(workspace=args.workspace, runtime=args.runtime)
    result = await agent.run(
        "List the Python files in this repository and say in one sentence what "
        "each one does. Do not edit anything."
    )
    print("success:", result.success)
    print("session:", result.metadata["session_id"])
    print(result.final_message)

    conversation = Conversation(
        workspace=args.workspace, runtime=args.runtime, approval_handler=answer_approval
    )
    try:
        first = await conversation.run("Which function retries the connection? Answer briefly.")
        print("turn 1:", first.final_message)
        second = await conversation.run("How many attempts does it make by default?")
        print("turn 2:", second.final_message)
    finally:
        await conversation.close()


if __name__ == "__main__":
    asyncio.run(main())
```

```bash
python examples/python-sdk/run_agent.py --workspace . --runtime codex
```

**Expected result:** `success: True`, the session id and the list of files
from the single task, then `turn 1:` and `turn 2:` with the two answers. Any
approval the harness asks for is printed as `[approval] denied: …`.

The harness uses its own default model. `success` means the harness ended its
turn. See [Run an external harness](external-harness.md).

## Start a flow

**When to use it:** several agents should plan, build and review one change,
and your program acts on the outcome.

```python title="start_flow.py"
import asyncio
import sys

from garuda.sdk import FlowRefused, Flows


async def main() -> int:
    flows = Flows(".")
    try:
        run = await flows.start("plan-build-review", "Add bounded retry handling")
    except FlowRefused as refused:
        sys.exit(f"{refused.code}: {refused.message}")
    print("watch with: garuda flow show", run.flow_id)
    result = await run.wait()
    trajectory = flows.trajectory(result.flow_id)
    print(result.state, result.stop.code if result.stop else "")
    print("review:", (result.review or {}).get("status"))
    print("cost reported by harnesses:", trajectory["summary"]["reported_cost_usd"])
    return 0 if result.completed else 3


sys.exit(asyncio.run(main()))
```

**Expected result:** a `watch with:` line as soon as the flow is admitted;
then, when it ends, its state and stop code, the review status and the cost the
harnesses reported. The exit code is `0` when the flow completed and `3` when
it stopped. A refusal (unknown flow, missing roles) exits with its code and
message.

The flow's roles come from your `garuda.yaml`; `garuda flow list` shows the
flows you can run. See [Run workflows from Python](workflows.md).

## Follow a flow step by step

**When to use it:** you want a progress line per step while the flow runs, and
a table of who ran what at the end.

```python title="follow_flow.py"
import asyncio

from garuda.sdk import Flows


async def main():
    flows = Flows(".")
    run = await flows.start("plan-build-review", "Fix the failing test in tests/test_retry.py")
    async for event in run.events():
        if event.kind == "step_started":
            print(f"{event.step} #{event.attempt} started")
        elif event.kind == "step_finished":
            print(f"{event.step} #{event.attempt} {event.status} {event.code or ''}")
        elif event.kind == "paused":
            print(f"waiting ({event.code}) until {event.reset_at}")
    result = await run.wait()
    for step in result.steps:
        print(step.step, step.role, step.runtime, step.model, step.status)
    print("completed:", result.completed)


asyncio.run(main())
```

**Expected result:** a `started` and a `done` or `stopped` line for each step
attempt, a `waiting` line if the flow pauses for a usage limit or an outage,
then one line per attempt with its role, harness, model and status, and
`completed: True` or `False`.

## Next steps

<div class="grid cards" markdown>

-   :material-book-open-variant: **Python SDK overview**

    ---

    What the SDK can do, and which page covers what.

    [:octicons-arrow-right-24: Python SDK](index.md)

-   :material-school-outline: **Tutorial**

    ---

    Call Garuda from Python, step by step.

    [:octicons-arrow-right-24: Call Garuda from Python](../use-cases/automate.md#call-garuda-from-python)

-   :material-console: **CLI reference**

    ---

    The same operations from a terminal.

    [:octicons-arrow-right-24: CLI reference](../reference/cli.md)

</div>
