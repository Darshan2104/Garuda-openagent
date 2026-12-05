# Python SDK

`run_agent.py` drives Claude Code from Python with Garuda's SDK: one task with
`SoftwareAgent`, then a two-turn `Conversation` that keeps one harness
session open and answers its approval requests in code. Every run is saved as
a Garuda session, like a CLI run.

## Prerequisites

- Garuda installed in the active virtual environment (the SDK is the
  `garuda.sdk` package; there is nothing else to install).
- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).
  No `garuda.yaml` is needed.

## Run

```bash
garuda starter example reconnect ~/garuda-reconnect
python examples/python-sdk/run_agent.py --workspace ~/garuda-reconnect
garuda sessions --limit 3
```

`--runtime` takes any runtime id from `garuda runtime list`; the default is
`claude`.

## Expected output

Four labelled parts, in this order; with Claude Code the text after each is
the model's answer. From a run on the fake harness, whose answer is always
`done.`:

```text
success: True
session: 90a27020-e247-44b3-8ec9-b5b2b0a93706
done.

turn 1: done.

turn 2: done.
```

The exit status is `0`. `garuda sessions` lists two new sessions: one for the
`SoftwareAgent` run (its task is the first prompt) and one for the
conversation (named after its first turn).

## What the SDK does and does not do

- `SoftwareAgent(runtime="claude").run(task)` runs one ACP turn in a new
  harness session and returns an `AgentResult` with `success`,
  `final_message`, `turns` and `metadata["session_id"]`. `success` means the
  harness finished its turn; it is not verification.
- On an external runtime the harness uses its own default model. `model`,
  `agent`, `mode`, `mcp_config`, custom tools, `resume` and `events` are
  refused (`OptionsUnsupportedOnRuntime`, `ToolsUnsupportedOnRuntime`). The
  SDK takes no role from `garuda.yaml`: to pick an exact model per task, use
  `garuda run --role NAME` or a flow.
- `SoftwareAgent` answers no approvals: every request is denied and recorded.
  `Conversation(approval_handler=...)` calls your async function with each
  request and allows it when the function returns `True`.
- With `runtime="native"` (the default) the SDK runs Garuda's own loop, which
  takes `model=`, custom tools, streaming deltas and `resume=`, and needs a
  provider API key.

See [Dashboard, SDK, and service surfaces](../../docs/guides/external-harnesses.md#dashboard-sdk-and-service-surfaces).

## Verified

The script ran end to end on the fake ACP harness (`--runtime` set to a fake
runtime id); `tests/test_examples.py` repeats that run. It was not run against
Claude Code, because the SDK cannot pin the `haiku` model.
