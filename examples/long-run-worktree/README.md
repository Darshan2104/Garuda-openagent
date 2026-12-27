# A long step in its own worktree

One coder step that may work for hours: `long_run` keeps prompting the same
step over many turns, starting a fresh harness session every 15 turns or 2
hours, and pauses when 3 turns in a row change nothing. `limits` stop a step
that goes silent or runs past its deadline. `isolation: worktree` runs the
whole flow in its own Git worktree, so your checkout is untouched until you
merge the result.

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).
  `long_run` works on external (ACP) steps only, not on the native loop.
- A Git repository with at least one commit and no submodules.
- Docker, to check the work when you merge it.

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/long-run-worktree/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

## Run

```bash
garuda flow run overnight -t "Add observable disconnected/reconnecting/connected status to RetryClient, with tests for every transition"
garuda flow show latest
```

For a run you leave alone, add `--check "python -m pytest -q"` (Linux). A
checked flow runs each step in a supervised worker, so after Ctrl-C, a reboot
or a usage limit `garuda flow resume latest` continues the step. A flow
without checks cannot resume a step that was interrupted half-way
(`flow.quarantined`); see
[Resume after an interruption](../../docs/workflows/recovery.md#what-to-do-when-a-flow-stops).

## Expected output

From a run on the fake harness (a real step takes many turns):

```text
Session 550d9c9a-... works in worktree ~/.agent/worktrees/25bf7cfbaacb2bea/550d9c9a-... on branch garuda/550d9c9a-...
[garuda] build (attempt 1): done
[garuda] verification: unavailable
[garuda] flow worked in worktree ~/.agent/worktrees/... on branch garuda/550d9c9a-...; your checkout is unchanged (a separate checkout, not a sandbox)
[garuda] to integrate: garuda sessions merge 550d9c9a --check 'COMMAND'
{"flow_session": "550d9c9a-d66c-4209-8a84-2a44ee51c6be", "state": "completed"}
```

`flow show latest` adds the turn count, the worktree and a checkpoint per
attempt:

```text
flow overnight: completed
  build (attempt 1): done; outputs: summary; claude/sonnet; 1.8s; 1 turns, 0 rotations
  measured 1 of 1 attempts: 1 session(s); prompts ~145 tok; peak context ?; cost not reported
  worktree: ~/.agent/worktrees/25bf7cfbaacb2bea/550d9c9a-... (branch garuda/550d9c9a-...)
  checkpoint 1: build attempt 1; 1b5fba844086; 2026-12-05T19:17:08+00:00
```

While the step runs, `garuda flow show latest` prints a `live:` line with the
turn, and `garuda sessions` lists the step's session.

## Merge the work

`garuda sessions merge` runs your checks in Docker against the merged tree
(read-only, no network) and publishes `refs/garuda/integration/<id>`. It never
changes your checkout; it prints the `git merge --ff-only` command to apply.
The default image is `python:3.12-slim`, which has no pytest, so build one:

```bash
printf 'FROM python:3.12-slim\nRUN pip install --no-cache-dir pytest\n' | docker build -t my-checks -
garuda sessions merge FLOW_ID --check "python -m pytest -q -p no:cacheprovider" --image my-checks
garuda sessions remove-worktree FLOW_ID
```

`FLOW_ID` is the ID (or a unique prefix) from the `to integrate:` line. The
merge prints:

```text
[garuda] check passed in Docker: python -m pytest -q -p no:cacheprovider
[garuda] integration commit 019f084b... published as refs/garuda/integration/550d9c9a-...
[garuda] to apply it, with main checked out:
  git -C ~/garuda-reconnect merge --ff-only 019f084b...
```

The checkout is mounted read-only, so `-p no:cacheprovider` stops pytest from
trying to write its cache. `remove-worktree` refuses while the work is
unpublished (`worktree.unmerged`); `--force` removes it anyway.
`garuda flow rollback FLOW_ID --to N` restores the worktree to checkpoint `N`.

## The keys

| Key | Here | Range and default |
|---|---|---|
| `isolation` | `worktree` | `shared` (default) or `worktree`; `garuda flow run --isolation shared` overrides it once |
| `limits.silence_min` | 30 | 1 to 1440: stop after this long with no output and no tool running |
| `limits.tool_silence_min` | 120 | 1 to 1440, at least `silence_min`: the same while a tool call runs |
| `limits.deadline_min` | 600 | 1 to 10080: the step's wall-clock budget |
| `long_run.max_hours` | 8 | 1 to 24 (default 12): the whole step's budget |
| `long_run.session_turns` / `session_hours` | 15 / 2 | 1 to 200 (20) / 1 to 24 (4): when to start a fresh harness session |
| `long_run.max_turns` | 150 | 1 to 1000 (200) |
| `long_run.no_progress_turns` | 3 | 1 to 50 (3): turns with no measurable change before the step pauses |

A step stopped by a limit (`flow.step_deadline`, `flow.step_silent`,
`flow.step_no_progress`, `flow.step_max_turns`) resumes with
`garuda flow resume latest`, and the new attempt gets a brief of how far the
earlier ones got. Details: [Long steps](../../docs/workflows/long-running-steps.md#long-steps-the-turn-loop)
and [Step limits](../../docs/workflows/long-running-steps.md#step-limits).

## Verified

Config validated with `garuda config check`. The flow ran end to end on the
fake harness in a worktree, with `flow show`, `sessions merge` and
`remove-worktree` run against it; `tests/test_examples.py` repeats the flow
run. The dashboard cannot start a worktree flow (`starter.isolation_unsupported`).
