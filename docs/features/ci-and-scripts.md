# CI and scripts

Run Garuda from a shell script, a cron job or a CI job, and decide what to do next from its exit status and JSON output.

Every Garuda command can run without a terminal. A script reads the exit
status, parses JSON output and keeps a trajectory file. This page covers a
single harness run (`garuda run`) and a flow run (`garuda flow run`) from shell
scripts, your own cron jobs and CI.

| You run | The script reads | Section |
|---|---|---|
| `garuda run` | Exit status, `--json` events, `garuda sessions show SESSION --json` | [A single harness run](#a-single-harness-run) |
| `garuda flow run` | Exit status, the last stdout line, `garuda flow show FLOW_ID --json` | [A flow run](#a-flow-run) |

## When to use it

- A nightly job that asks Garuda to fix lint or update a changelog.
- A CI job that reviews a pull request or runs a flow and fails on a bad result.
- A shell script that starts work and decides what to do from the result.

Garuda has no scheduler of its own (the hourly
[quota-recovery check](scheduled-recovery.md) is the only one). Use cron, CI or
your job runner to decide when Garuda runs.

## Before you start

- Garuda installed where the job runs, called by its absolute path when the
  job has a minimal environment (cron).
- For a native run: a provider API key in the job's environment.
- For a role, `--runtime` or a flow: the harness installed and logged in for
  the user the job runs as, and your `garuda.yaml` roles.
- `jq`, for the examples that parse JSON.

## Quick example

```bash title="fix-tests.sh"
name="fix-$(date +%Y%m%d-%H%M)"   # session names must be unique in a project
if garuda run --mode eval --deadline-sec 1800 --name "$name" --check "python -m pytest -q" -t "Make the test suite pass"; then
  garuda sessions show "$name" --json > session.json
  jq '.verification' session.json
else
  echo "Garuda could not finish (exit $?)" >&2
fi
```

The exit status says whether the run finished; `verification` in
`garuda sessions show` says whether your `--check` passed. Check both.

!!! tip "Fail fast on a broken setup"
    Make `garuda doctor` the first step of a job. It exits `1` when the setup
    has an error and sends no prompt. See [Diagnostics](diagnostics.md).

## Exit codes

| Code | `garuda run` | `garuda flow run` and `garuda flow resume` |
|---|---|---|
| `0` | The run completed | The flow completed |
| `1` | The run ran and failed (for example the turn or time budget ran out) | Empty task (`task.missing`) |
| `2` | Refused before it started: `Error: CODE: message` on stderr | Refused before the first step: `Error: CODE: message` on stderr |
| `3` | A `--no-edits` run changed the workspace; its output is withheld | The flow stopped; the last stdout line names the stop code |
| `130`, `143` | Interrupted by Ctrl-C or SIGTERM | Terminated (`flow.interrupted`) |

The full table is in the [CLI reference](../reference/cli.md#exit-codes).

A flow without checks that is interrupted by SIGTERM or Ctrl-C during a step
exits `143` or `130`. When Garuda can prove the step left no process behind,
the attempt is recorded `stopped` with `flow.interrupted` and
`garuda flow resume FLOW_ID` runs that step again; otherwise the attempt is
quarantined and the resume refuses. This matters for a CI job that is
cancelled or times out: see
[Interruptions and quarantine](../workflows/recovery.md#interruptions-and-quarantine).

## A single harness run

| Flag | Use in a script |
|---|---|
| `--json` | Print one JSON event per line on stdout: `type`, `timestamp`, `session_id`, `payload` |
| `--quiet` | Print only the final message |
| `--trajectory FILE` | Also save the run's events to a JSONL file |
| `--check COMMAND` | An acceptance check to run after the session (repeatable). Its result is the session's verification |
| `--no-edits` | Run read-only and compare the workspace afterwards; exit `3` if it changed |
| `--mode eval` | Native completion gates that require evidence before the run may finish |
| `--deadline-sec N` | Wall-clock budget |
| `--max-turns N` | Turn budget (native harness only) |
| `--max-run-tokens N`, `--max-run-cost-usd X` | Token and reported-spend caps for the whole native run tree |
| `--bg` | Queue the run and print only the session id |
| `--name NAME` | Name the session so later commands can find it. Names are unique in a project (`session.name_taken`) |

```bash
garuda run --json --mode readonly -t "List the public functions in src/api" > events.jsonl
jq -r 'select(.type == "tool_call") | .payload.name' events.jsonl
jq 'select(.type == "session_end") | .payload' events.jsonl
```

Event types include `session_start`, `user_message`, `model_response`,
`tool_call`, `tool_result`, `verification` and `session_end`. On an external
harness, `--json` prints the harness's normalized events and its summary
lines go to stderr.

Read a saved session afterwards with `garuda sessions show SESSION --json`. It
returns the record the dashboard uses: `label`, `state`, `verification`,
`self_check`, `approvals`, `artifacts` and more. Queue work and poll it:

```bash
id=$(garuda run --bg --check "python -m pytest -q" -t "Fix the failing tests")
while garuda sessions show "$id" --json | jq -e '.label | IN("queued", "working", "waiting")' >/dev/null; do
  sleep 10
done
garuda sessions show "$id" --json | jq '{label, verification}'
```

Without `--role` or `--runtime`, `garuda run` uses the native harness and needs a
provider API key. With `--role NAME` or `--runtime claude` it runs on that
harness instead: then `--max-turns` and the spend caps are refused
(`run.acp_limit_unenforceable`), `--mode eval` adds no native gates, and
`--no-edits` needs the harness's Docker confinement image.

## A flow run

`garuda flow run` has no `--json` flag. It prints progress lines on stdout and,
as the **last stdout line**, one JSON object:

```json title="Last stdout line"
{"flow_session": "4fa635bb-e5c1-4640-a343-a20ef221f71f", "state": "completed"}
{"flow_session": "a221527f-454e-4c6d-b84c-9a5ab8ff2433", "state": "stopped", "code": "flow.step_failed"}
```

As soon as the flow is admitted it writes
`[garuda] flow FLOW_ID started (watch: garuda flow show FLOW_ID)` to stderr, so
another process can watch it. After the run, `garuda flow show FLOW_ID --json`
prints the whole trajectory and `garuda flow export FLOW_ID --out trace.jsonl`
writes it as JSONL.

```bash title="run-flow.sh"
garuda flow run plan-build-review -t "Add bounded retry handling" --check "python -m pytest -q" > flow.out
status=$?
flow=$(tail -n 1 flow.out | jq -r .flow_session)
garuda flow show "$flow" --json > trajectory.json
jq '{state, stop, verification: .verification.status}' trajectory.json
[ "$status" -eq 3 ] && echo "stopped; continue with: garuda flow resume $flow"
```

Flow steps run on the harnesses their roles name, so the machine running the
job needs those harnesses installed and logged in, and your `garuda.yaml`
roles.

!!! note "Linux only"
    `--check` on a flow runs on Linux only. Elsewhere the flow is refused
    before its first step.

For a flow that runs while nobody watches:

- [Notifications](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits)
  tell a person when a flow stops, pauses, waits for an approval or finishes.
- [`flows.keep_awake`](../workflows/run-watch-resume.md#keep-the-machine-awake)
  stops a laptop sleeping in the middle of a flow.
- [`infra_wait`](../workflows/recovery.md#infrastructure-failures-network-provider-harness-exit)
  turns a network drop, a provider outage or a harness that exited into a
  resumable stop instead of a failed step.

## Your own cron job

A crontab line that runs a read-only review every night at 02:00 and keeps a
log. Use absolute paths: cron starts with a minimal environment.

```text title="crontab"
0 2 * * * cd /home/me/project && /home/me/.venvs/garuda/bin/garuda run --no-edits -t "Review the last day of commits for bugs" >> /home/me/logs/garuda-nightly.log 2>&1
```

A flow on the same schedule only changes the command:

```text title="crontab"
30 2 * * * cd /home/me/project && /home/me/.venvs/garuda/bin/garuda flow run plan-only -t "Plan the next refactor of src/api" >> /home/me/logs/garuda-flow.log 2>&1
```

The native run needs its provider key in cron's environment (for example from a
file the job sources). A flow needs the harness logins of the user cron runs
as. If a flow stops on a usage limit, [scheduled recovery](scheduled-recovery.md)
can continue it.

## GitHub Actions

A single native run that reviews a pull request. It checks out the trusted base
branch, so the pull request's own `.agent/` files never run; the diff is only
data.

```yaml title=".github/workflows/garuda-review.yml"
name: Garuda review
on: pull_request
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          fetch-depth: 0
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install git+https://github.com/Darshan2104/Garuda-openagent.git
      - run: |
          git fetch origin "pull/${{ github.event.pull_request.number }}/head"
          git diff HEAD...FETCH_HEAD > review.diff
      - run: garuda run --agent reviewer --mode readonly --trajectory review.jsonl -t "Review the changes in review.diff and list concrete problems"
        env:
          OPENROUTER_API_KEY: ${{ secrets.OPENROUTER_API_KEY }}
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: garuda-trajectory
          path: review.jsonl
```

A flow job needs a runner where the flow's harnesses are installed and logged
in, which usually means a self-hosted runner:

```yaml title=".github/workflows/garuda-review.yml (another job)"
  flow:
    runs-on: self-hosted
    steps:
      - uses: actions/checkout@v4
      - run: garuda flow run plan-build-review -t "Fix issue ${{ github.event.issue.number }}" --isolation worktree | tee flow.out
      - run: garuda flow export "$(tail -n 1 flow.out | jq -r .flow_session)" --out flow-trace.jsonl
        if: always()
```

To turn a labelled issue into a reviewed pull request on a GitHub-hosted
runner, use the [GitHub Action](github-action.md) instead: it installs the
harness, stores its credential and publishes the approved flow for you.

!!! warning "What leaves the runner"
    The diff and the task reach the model provider or harness vendor. GitHub
    masks secrets in logs, and pull requests from forks do not receive them.

## Limits and gotchas

!!! warning "A finished run is not a correct run"
    A run's success is not proof the work is right. Use `--check` for criteria
    you can test, and read `verification` in `sessions show --json`.

- Read-only mode is a guardrail, not confinement. Use Docker workspaces for
  untrusted code.
- Headless runs have no one to answer approval prompts: asks are denied and
  recorded. Answer from another shell with `garuda approvals answer`.

## Next steps

<div class="grid cards" markdown>

-   :material-school: **Tutorial: scripts and CI**

    ---

    The same ideas as recipes you can copy, one at a time.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/automate.md#use-garuda-in-scripts-and-ci)

-   :material-play-circle-outline: **Run, watch and resume flows**

    ---

    Everything `garuda flow run`, `flow show` and `flow resume` do.

    [:octicons-arrow-right-24: Flows from the command line](../workflows/run-watch-resume.md)

-   :material-language-python: **Python SDK**

    ---

    Call the harness or run a flow from a Python program instead of a shell.

    [:octicons-arrow-right-24: SDK](../sdk/index.md)

-   :material-clock-outline: **Scheduled recovery**

    ---

    Continue a flow that stopped on a usage limit, on an hourly check.

    [:octicons-arrow-right-24: Scheduled recovery](scheduled-recovery.md)

</div>

More: [Run workflows from Python](../sdk/workflows.md), and the flags of
[`garuda run`](../reference/cli.md#garuda-run) and
[`garuda flow run`](../reference/cli.md#garuda-flow-run).
