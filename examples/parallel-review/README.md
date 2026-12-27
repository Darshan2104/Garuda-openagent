# Parallel review group: fan out, then merge

A coder builds; two reviewers (`security` on Opus and `tests` on Sonnet) read
the result at the same time; a lead takes both sets of findings and merges
them into one final change.

```text
build (coder) ──▶ audit: security ┐
                  audit: tests    ┴──▶ merge (lead)
```

A parallel group in a `garuda.yaml` flow is always a group of **read-only
reviewers** of one snapshot of the workspace. To have several agents edit at
once inside a flow, use a delegate step with `mode: edit`
([Parallel editing](../../docs/workflows/defining-flows.md#parallel-editing)) or an
[orchestrate step](../../docs/workflows/orchestrate.md); both are off by default. Or
run separate sessions in their own worktrees
(`garuda run --bg --isolation worktree`, see
[Worktree sessions](../../docs/harness/sessions.md#worktree-sessions)).

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).
- Docker, and an image with `claude-agent-acp` installed and logged in for the
  container user. An external parallel member must be a `permissions: readonly`
  role, and Garuda runs every read-only external role in Docker confinement.
  Build the image yourself (Garuda never pulls it) and put its name in
  `harnesses.claude.confinement.image`. See
  [Read-only external harnesses run in Docker](../../docs/workflows/roles.md#read-only-roles-run-in-docker).
- If you have no such image, use [review-loop](../review-loop/README.md)
  instead: a single reviewer that runs without Docker.

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/parallel-review/garuda.yaml ~/.agent/garuda.yaml
# edit harnesses.claude.confinement.image to name your image
garuda config check
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

## Run

```bash
garuda flow run fan-out-review -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests"
garuda flow show latest
```

Run it without `--check` and without a `checks:` key in your `garuda.yaml`: a
checked flow refuses parallel groups (`flow.parallel_verification_unavailable`),
and the dashboard only offers the command to copy. On Linux,
`approvals.owned_shapes: true` in your user `garuda.yaml` allows both
([Parallel groups](../../docs/workflows/checked-flows.md#parallel-groups)). Run your
tests yourself after the flow, or check the result with
`garuda sessions merge` on a worktree flow.

## Expected output

One line per step attempt. The group shows as one step; its members run at
once and each records its own session:

```text
[garuda] build (attempt 1): done
[garuda] audit (attempt 1): done
[garuda] merge (attempt 1): done
[garuda] verification: unavailable
{"flow_session": "<uuid>", "state": "completed"}
```

`merge` receives every member's `findings`. To use one member only, name it:
`inputs: [{type: findings, from: "audit:security"}]`.

## Verified

This config loads with Garuda's own loader and runs end to end on the fake
harness with a simulated Docker boundary in `tests/test_examples.py`. It was
not run against a real Docker image.
