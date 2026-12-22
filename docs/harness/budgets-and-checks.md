# Budgets and acceptance checks

Cap a run's time, turns and spend, and make "done" mean your own check passes.

Budgets stop a run that goes on too long or costs too much. Acceptance checks
are commands you choose (your test suite, a linter) that Garuda runs after the
session; their result, not the agent's word, decides whether the work is
**verified**.

## When to use it

- You want a run to stay small and predictable.
- "Done" should mean "my test command passes", not "the agent says so".
- A small model keeps retrying the same failing command.

## Quick example

```bash
garuda run --deadline-sec 900 --max-turns 30 --max-run-cost-usd 2 \
  -t "Fix the flaky test in tests/test_cache.py" --check "python -m pytest -q"
```

```text title="What you should see"
[garuda] verification: passed (user-request)
```

The run stops after 15 minutes, 30 turns or 2 dollars of reported spend,
whichever comes first. Then Garuda runs your check and records the result.

## How to use it

### Turn and time limits

| Option | Agent definition | Meaning |
|---|---|---|
| `--max-turns N` | `limits.max_turns` | Maximum agent turns (`build` default: 200) |
| `--deadline-sec N` | `limits.deadline_sec` | Wall-clock budget. The agent paces itself against it and keeps turns in reserve to finish cleanly |

When a budget runs out, the run winds down: one final turn to commit an
answer, then a forced final submission. `--deadline-sec` is better than
`--max-turns` when one command may run for minutes. Rigorous mode shares one
deadline across planning, execution, critique and repairs; if it passes before
execution starts, the run reports the unexecuted plan, labelled as such.

### Cap tokens and cost

```bash
garuda run --max-run-tokens 400000 --max-run-cost-usd 2 -t "Refactor the cache module"
```

- `--max-run-tokens N` caps tokens across the whole native run tree: main
  calls, summaries, the verifier, collection jobs, rigorous mode's planner and
  critic, and every subagent share one budget. Each call reserves its estimated
  prompt plus its output ceiling before it is sent; reported usage is charged
  even when it exceeds the reservation. When the budget is gone the run stops
  with `spend_limit`.
- `--max-run-cost-usd X` stops admitting calls once provider-reported spend
  reaches X. It is a stop, not a prepaid maximum: a call in flight can
  overshoot. If a call returns no reported cost, the dollar budget cannot be
  enforced for that model and no further calls are admitted, unless
  `--max-run-tokens` is also set. Use both for models whose pricing is unknown.
- Retries and failed calls still cost tokens and are charged; a crashed run's
  in-flight calls are charged their reservation on resume.
- `--resume` with these flags continues from the source session's recorded
  spend instead of zero (`spend_inherited` in the new session). If the source
  recorded none, a dollar-only cap refuses to admit calls and a token cap starts
  from zero and says so.

See what a run spent:

```bash
garuda sessions show latest
garuda sessions show latest --json
```

```text title="What you should see"
Spend: native_run_tree; caps: tokens=400000, USD=2; settled tokens: 1200; reserved tokens: 0; cost: unknown; known settled USD (lower bound): 0.03
```

Unknown cost is shown as unknown, never zero. Your provider's billing page is
the authority on cost.

### Stop a run repeating the same failing call

On by default. The harness counts identical failures per call (same tool,
same arguments, same error) across the whole session:

1. **Steer** after 3 identical failures: the next turn gets a note naming the
   call and its error.
2. **Block** once a call has failed identically 4 times: the next identical
   call is not run and gets a `[repeat blocked]` result with the original
   error.
3. **Stop** after 5 blocked attempts: the run winds down with session-end
   reason `repeated_failure`.

Calls whose result may depend on time or outside state (waits, network
clients, process probes, timeouts, web, browser and MCP tools) are never
blocked. A successful change to the workspace lets every recorded call run once
more. While a background task is running, or for 5 minutes after a detached
launch, nothing is blocked; when that ends, every recorded call runs once
more. Responses that call no tool are counted too: after 5 in a row the run
winds down with reason `no_tool_calls`.

```yaml title="In an agent definition"
limits:
  repeat_failure_steer_after: 3   # 0 turns a step off
  repeat_failure_block_after: 4
  repeat_failure_stop_after: 5
  no_tool_stop_after: 5
```

Each step is a `repeated_failure` event in the session log.

### Acceptance checks

```bash
garuda run --name fix-tests -t "Fix the failing tests by changing src/ only" --check "python -m pytest -q"
garuda sessions show fix-tests
```

- After the session ends, Garuda runs each `--check` command (repeat the flag
  for more) and records a receipt: who asked for it, the exact command, the code
  it ran against, and the result.
- The session's **verification** becomes `passed` or `failed`. Without a
  check it is `unavailable`.
- A check cannot pass if it changes the code it checks, or if the session
  changed test setup it relies on (for example `conftest.py` for pytest).
  Composed launchers such as `uv run python -m pytest` or
  `poetry run python -m pytest` are recognised the same way.
- Checks can also come from the `checks:` list in your `garuda.yaml`, or in a
  project `garuda.yaml` once you trust it with `garuda config trust`
  ([Workflows](../workflows/index.md)).
- A check runs through the agent's permission ceiling: a command your rules
  deny is refused rather than run.

### The agent's own self-check

The agent's completion is recorded separately as `self_check`:

| Value | Meaning |
|---|---|
| `passed` | The completion was approved and that attempt ran a verification command that runs or asserts something (not only `cat`, `ls` and similar) |
| `no_evidence` | Approved without such a command |
| `failed` | The completion check failed |
| `null` | No self-check reported |

After a failed build, compile or test, a completion backed only by display
commands is rejected until a passing check is included.

A completion whose summary says the agent wrote, created, saved or updated a
named file (for example "Wrote x-summary.md.") is rejected when the file does
not exist and nothing in the session shows it being written. The rejection
names the file and asks the agent to write it, or to correct the summary. Any
of these counts as written:

- the file exists in the workspace when the completion is checked;
- a successful `write_file`, `edit` or `multi_edit` on that path;
- the session's workspace changes listing it;
- a `bash` command whose text names it, such as `echo … > x-summary.md`.

Git-ignored files count, because the check does not rely on the workspace
changes alone. A summary that only mentions or describes a file ("read
notes.md", "a summary of notes.md", "Settings are saved to config.json", "Wrote
a test that checks out.md") is not a claim. The check runs before any verification commands, in every mode, and
has no setting. It checks that the file was written, not what it contains, and
a false claim to have updated a file that already exists is not caught.

`self_check` never counts as verification.

For stricter completion checking, use
[`--mode eval` or `rigorous`](modes.md#run-modes).

## Examples

### A fifteen-minute fix that must pass the tests

Use this for a small, well-defined fix. The deadline keeps it short, and the
check decides whether it worked.

```bash
garuda run --name fix-cache --deadline-sec 900 \
  -t "Fix the flaky test in tests/test_cache.py" --check "python -m pytest -q tests/test_cache.py"
garuda sessions show fix-cache
```

### Two checks: tests and lint

Use more than one `--check` when "done" has several parts. Repeat the flag;
Garuda runs each command and records a receipt for each.

```bash
garuda run -t "Add a /health endpoint to src/api/app.py and a test for it" \
  --check "python -m pytest -q" --check "ruff check src"
```

### Cap a model whose price Garuda does not know

Use a token cap for a local or unpriced model. A dollar cap alone stops
after the first call there, because no cost is reported.

```bash
garuda run --max-run-tokens 400000 -t "Refactor the cache module"
```

## In a workflow

Flow steps are bounded in `garuda.yaml` with step `limits` (`deadline_min`,
`silence_min`) and the flow's `checks`, which run once after every step has
settled. On an external runtime, `--deadline-sec` cancels the turn when it
runs out (`run.deadline_exceeded`), while `--max-turns`, `--max-run-tokens` and
`--max-run-cost-usd` are refused: the harness makes its own model calls. See
[Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "A cost cap is a stop, not a prepaid maximum"
    - A call in flight can overshoot `--max-run-cost-usd`.
    - A dollar cap with an unpriced model stops after the first call. Add a
      token cap.
    - Token counts before a call are estimates; actual usage can exceed a
      reservation.

!!! note "Exit code 0 is not verification"
    Exit code `0` means the completion was accepted, not that checks passed;
    read `verification` in `garuda sessions show`.

## Next steps

<div class="grid cards" markdown>

-   :material-tune: **Modes**

    ---

    Stricter completion checks with `--mode eval` or `rigorous`.

    [:octicons-arrow-right-24: Modes](modes.md)

-   :material-history: **Sessions**

    ---

    Read a run's verification, spend and outcome.

    [:octicons-arrow-right-24: Sessions](sessions.md)

-   :material-chart-line: **Usage, cost and limits**

    ---

    Spend caps and runtime capacity across runs.

    [:octicons-arrow-right-24: Usage, cost and limits](../features/usage-and-limits.md#spend-caps-on-a-native-run)

</div>

More: [CLI reference: `garuda run`](../reference/cli.md#garuda-run) ·
[Configuration reference](../reference/configuration.md#checks) ·
Tutorials: [Cap time, turns, and cost](../use-cases/change-code.md#cap-time-turns-and-cost),
[Verify the result with your own check](../use-cases/change-code.md#verify-the-result-with-your-own-check),
[Stop a run repeating the same failing call](../use-cases/change-code.md#stop-a-run-repeating-the-same-failing-call)
