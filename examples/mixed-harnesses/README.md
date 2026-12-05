# Mixing harnesses in one flow

Each step can run on a different harness. Here Claude Code plans (Sonnet) and
reviews (Opus), and **OpenCode** builds with whatever model OpenCode is
configured to use. A comment in `garuda.yaml` shows the same coder on
**Codex** instead.

```text
plan (claude · sonnet) ──▶ build (opencode) ──▶ review (claude · opus)
```

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).
- OpenCode installed and connected to a provider (`opencode auth login`), or
  Codex logged in with its ACP adapter. Exact commands are in
  [Vendor setup](../../docs/guides/external-harnesses.md#vendor-setup).

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/mixed-harnesses/garuda.yaml ~/.agent/garuda.yaml
garuda runtime inspect opencode
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

`runtime inspect opencode` shows `login state unknown`: OpenCode has no login
check Garuda can run, so confirm yours with `opencode auth list`.

## Run

```bash
garuda flow run mixed-build -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
garuda flow show latest
```

## Expected output

From a run on the fake harness; a real run prints the same lines:

```text
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: unavailable
{"flow_session": "a7760714-f6b7-4f9b-87d4-75d04aaac026", "state": "completed"}
```

`flow show latest` names the harness (and model, where Garuda set one) on
each attempt, for example `build (attempt 1): done; outputs: patch; opencode`.

## Rules for each harness

| Harness | `model_id` | `effort` | `permissions` |
|---|---|---|---|
| `claude` | An exact Claude Code id: `haiku`, `sonnet`, `opus`, `fable`, or a full id | `low`, `medium`, `high` | Any; `readonly` needs Docker |
| `codex` | An exact id such as `gpt-6.2-sol` (needs codex-acp 2.9.0) | `low`, `medium`, `high` | Any; `readonly` needs Docker |
| `opencode` | Not allowed (`role.options_unproven`): set the model in OpenCode's own config | Not allowed | `auto` or `yolo` only (`role.mode_unenforced` otherwise) |
| `native` | A LiteLLM model name such as `openrouter/...`; needs that provider's API key | `minimal` to `high` | Any |

The reviewer only has to differ from the coder in harness or model to be
independent, so a Claude reviewer of an OpenCode coder always is.

## Verified

Config validated with `garuda config check`; the flow ran end to end on the
fake harness, and `tests/test_examples.py` repeats that run. It was not run on
real OpenCode or Codex.
