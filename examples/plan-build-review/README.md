# Plan, build and review with two models

A three-step flow on Claude Code: **Fable** plans, **Opus** builds, **Fable**
reviews. If the reviewer requests changes, the coder gets one more round
(`max_rounds: 1`). Your tests, passed with `--check`, decide whether the result
is verified. [Your first flow](../../docs/workflows/first-flow.md) walks through
this example line by line.

```text
plan (planner · fable) ──▶ build (coder · opus) ──▶ review (reviewer · fable)
                                ▲                          │
                                └── changes requested ─────┘
```

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md),
  on a plan that offers `fable` and `opus`. Any other pair of Claude Code
  models works: change `model_id`, keeping the reviewer's model different
  from the coder's.
- Linux for `--check` on a flow. On macOS, leave `--check` out and run the
  tests yourself.

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/plan-build-review/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

`config check --probe` should print `[ok]` for `coder`, `planner` and
`reviewer`. `role.model_unavailable` means your Claude plan does not offer that
model id: pick another one.

## Run

```bash
garuda flow run plan-build-review-local -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests" --check "python -m pytest -q"
garuda flow show latest
git diff
```

## Expected output

`flow run` (this run was on the fake harness; a real run prints the same lines):

```text
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
[garuda] review (attempt 1): done
[garuda] review_approved after 1 round(s) (a review, not verification)
[garuda] verification: passed (user-request)
{"flow_session": "d3f1010e-b62f-4178-bb3a-078ecc2891bb", "state": "completed"}
```

`flow show latest`:

```text
flow plan-build-review-local: completed
  verification: passed (user-request)
    check 1: passed, host, exit 0, 5.4s: python -m pytest -q
  review of build: approved; packet coverage: complete
  plan (attempt 1): done; outputs: plan; claude/fable; 21.0s
    prompt ~72 tok (288 chars); sessions 1, turns 1, tool calls 0; ...
  build (attempt 1): done; outputs: patch; claude/opus; 15.8s
    ...
  review (attempt 1): done; outputs: review; claude/fable; 20.3s
    ...
```

If the reviewer requests changes, you see `build (attempt 2)` and a second
`review` before the verdict. `flow.review_changes_requested` means it still
wanted changes after the last round.

## How the roles are held back

- The planner and reviewer run with `permissions: smart` and
  `harness_mode: default`: Claude Code asks before every change, and a flow
  step has nobody to answer, so they read but do not edit. This is a
  guardrail. For a real read-only boundary, give them
  `write_policy: no-edits` and a Docker confinement image (as Garuda's packaged
  `plan-build-review` flow does); see
  [Read-only external harnesses run in Docker](../../docs/guides/safety-and-workspaces.md#read-only-external-harnesses-run-in-docker).
- The coder runs with `permissions: auto` so it can edit unattended, and may
  run `python -m pytest...` without asking (`approvals.allow`).

## If it stops

`garuda flow show latest` names the stopped step and the code. Because this is
a checked flow, `garuda flow resume latest` continues after a failed step,
Ctrl-C, or a usage limit; see
[Resume after an interruption or usage limit](../../docs/guides/sessions-and-flows.md#resume-after-an-interruption-or-usage-limit).

## Verified

Config loaded and probed against Claude Code adapter 0.110.1 (`fable`, `opus`
and the effort and mode settings were all offered). The flow ran end to end
with `--check` on the fake harness; `tests/test_examples.py` repeats that run.
