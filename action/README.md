# Garuda GitHub Action

Runs a Garuda flow on a task in its own Git worktree on the runner: by default
`plan-build-review` (a plan, an implementation, and a review by a different
model). When the flow completes with an approved review and your check passes,
the Action opens a pull request with `garuda flow publish`. Garuda never merges.

Full guide: <https://darshan2104.github.io/Garuda-openagent/features/github-action/>.
A complete workflow (label an issue `garuda`, get a pull request and an issue
comment) is in `examples/github-action/garuda-on-label.yml`.

## Usage

```yaml
permissions:
  contents: write
  pull-requests: write
jobs:
  garuda:
    runs-on: ubuntu-latest
    timeout-minutes: 60
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
          persist-credentials: false   # keep the push token away from the agents
      # Set up what your check needs here (setup-python, pip install, ...)
      - id: garuda
        uses: Darshan2104/Garuda-openagent/action@main
        with:
          task: ${{ steps.task.outputs.task }}  # built in an earlier step; see the example
          check: python -m pytest -q
          anthropic-api-key: ${{ secrets.ANTHROPIC_API_KEY }}
```

Pass untrusted text (an issue title or body) to `task` through `with:` or `env:`,
never interpolated into a `run:` script.

## Inputs

| Input | Default | Meaning |
|---|---|---|
| `task` | required | What to do |
| `flow` | `plan-build-review` | A packaged flow, or a flow defined in `config` |
| `check` | | Acceptance command, run as `garuda flow run --check` |
| `harness` | `claude` | `claude`, `codex`, or `none` (install nothing; `config` names the harness) |
| `model` | | Planner and coder model; Claude default `sonnet` |
| `reviewer-model` | | Reviewer model, different from `model`; Claude default `opus` (`sonnet` when `model` is `opus`); required on Codex |
| `config` | | Repository path of a `garuda.yaml` to use instead of `garuda init` |
| `anthropic-api-key` | | Claude Code with an API key |
| `claude-code-oauth-token` | | Claude Code with a token from `claude setup-token` |
| `openai-api-key` | | Codex with an API key |
| `publish` | `true` | Open a pull request when the flow is approved |
| `base` | checked-out branch | Pull request base branch |
| `title` | Garuda's | Pull request title |
| `protections` | `true` | Turn on `flows.protections`: a silence watchdog, and short outages are waited out |
| `github-token` | `github.token` | Token that pushes the branch and opens the pull request |
| `python-version` | `3.12` | Python for Garuda, 3.12 or later; your check keeps the job's own `python` |

## Outputs

| Output | Meaning |
|---|---|
| `flow-id` | The flow session id |
| `state` | `completed`, `stopped`, `error`, or empty when the flow never started |
| `stop-code` | Garuda's stop or error code when it did not complete |
| `verification` | `passed`, `failed`, or `none` (no check) |
| `pr-url`, `pr-number` | The pull request, when one was opened |

The step fails when the flow did not complete, the check failed, or publishing
failed. Outputs, the job summary and the `garuda-flow-<flow-id>` trajectory
artifact are written first.

## Credentials

Garuda starts the harness with only `PATH`, `HOME`, `USER` and `LANG`, so an
`ANTHROPIC_API_KEY` environment variable never reaches it. The Action stores the
credential where the vendor CLI reads it (`~/.claude/settings.json`, mode 600, or
`codex login --with-api-key`) and removes it right after the flow, also when a
step fails; a file that was there before is restored. Garuda never reads it.

The push token is kept away from the agents too. Check out with
`persist-credentials: false`: the Action then gives `github-token` to `git push`
only during the publish step, through git's environment config. If the checkout
stored a token, the Action warns, because the flow's agents can read it. This is
a guardrail, not isolation: the agents run as the runner's own user.

## Limits

- A pull request opened with the default `GITHUB_TOKEN` triggers no other
  workflows, so no CI runs on it. Pass a PAT or GitHub App token as
  `github-token` to get CI; with `persist-credentials: false` it is also the
  token that pushes.
- Issue text is untrusted input that reaches a model. Trigger on a label, which
  only maintainers can add (keep it out of issue templates); never on `issue_comment` or other events anyone can
  cause.
- Read-only roles (planner, reviewer) are held back by a guardrail, not by
  Docker confinement.
- Every run makes real model calls. Set `timeout-minutes` on the job.
- `--check` runs on Linux only, which GitHub-hosted Ubuntu runners are.
