# SDK examples

Complete programs you can copy. Each one runs from a Git checkout with Garuda
installed in the active virtual environment. The native examples need a
provider API key (for example `OPENROUTER_API_KEY`) or a
[local model alias](../harness/models.md#use-a-local-model); the harness examples need
Claude Code or Codex installed and logged in.

| Example | Runs on | Shows |
|---|---|---|
| [One task](#one-task) | Native | `SoftwareAgent.run` and the result |
| [Read-only review with JSON output](#read-only-review-with-json-output) | Native | An output schema and `result.output` |
| [Multi-turn conversation](#multi-turn-conversation) | Native | `Conversation`, an approval handler, two turns, `close()` |
| [Custom tool](#custom-tool) | Native | `register_tool` |
| [Run Claude Code or Codex](#run-claude-code-or-codex) | Harness | `runtime=`, approvals in a conversation |
| [Start a flow](#start-a-flow) | Flow roles | The CLI from Python |

## One task

```python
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

## Read-only review with JSON output

Create the agent definition and its schema in the repository:

```yaml
# .agent/agents/change-review.yaml
version: 1
extends: garuda/reviewer
description: Review uncommitted changes and report findings as JSON
output:
  schema: schemas/change-review.json
```

```json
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

Save the JSON as `.agent/agents/schemas/change-review.json`. Then:

```python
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

`result.output` is the value after schema validation, or `None`. A valid shape
does not make the findings true; treat them as a review.

## Multi-turn conversation

```python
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

`approve` allows only shell commands that run pytest; every other ask is
denied. `SoftwareAgent(...).conversation()` works too, but takes no approval
handler, so all asks are denied there.

## Custom tool

```python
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

The tool runs on the host with your permissions, outside the agent's
workspace backend. Keep it read-only, or set `effect` honestly.

## Run Claude Code or Codex

The repository ships this as
[`examples/python-sdk/run_agent.py`](https://github.com/Darshan2104/Garuda-openagent/blob/main/examples/python-sdk/run_agent.py):
one task with `SoftwareAgent`, then a two-turn `Conversation` that answers
approval requests in code.

```python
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

The harness uses its own default model. `success` means the harness ended its
turn. See [Run an external harness](external-harness.md).

## Start a flow

```python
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

The flow's roles come from your `garuda.yaml`; `garuda flow list` shows the
flows you can run. See [Run workflows from Python](workflows.md).

## See also

- [Python SDK overview](index.md).
- [Tutorial: call Garuda from Python](../use-cases/automate.md#call-garuda-from-python).
- [CLI reference](../reference/cli.md).
