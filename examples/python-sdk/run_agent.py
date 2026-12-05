"""Drive Garuda from Python: one task on Claude Code, then a two-turn conversation.

Run from a Git checkout you want to ask about:

    python run_agent.py --workspace ~/garuda-reconnect

`--runtime` takes any runtime id from `garuda runtime list` (default: claude).
Neither call edits files: the prompts ask for answers only, and every approval
the harness asks for is denied unless `answer_approval` below allows it.
"""

import argparse
import asyncio

from garuda.sdk import Conversation, SoftwareAgent


async def answer_approval(action: str) -> bool:
    """Called for each approval the harness asks for in the conversation."""
    print(f"[approval] denied: {action}")
    return False


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--workspace", default=".", help="Git checkout to work in")
    parser.add_argument("--runtime", default="claude", help="harness runtime id")
    args = parser.parse_args()

    # One task, one harness session. The harness uses its own default model:
    # model, agent and mode options are refused on an external runtime.
    agent = SoftwareAgent(workspace=args.workspace, runtime=args.runtime)
    result = await agent.run(
        "List the Python files in this repository and say in one sentence what "
        "each one does. Do not edit anything."
    )
    # success means the harness finished its turn, not that the answer was verified.
    print("success:", result.success)
    print("session:", result.metadata["session_id"])
    print(result.final_message)

    # Several turns in one harness session, with an approval handler.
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
