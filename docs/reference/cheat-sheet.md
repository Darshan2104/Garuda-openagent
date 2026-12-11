# Cheat sheet

Everyday commands, ready to copy, for when Garuda is installed and you know
what you want to run (new to Garuda? start with the
[Quickstart](../overview/quickstart.md)). Run them from your project directory, or add
`--workspace /path/to/project`. Every flag here is checked against the real
CLI in CI; the [CLI reference](cli.md) has every flag and its default.

Sections marked **native loop** run Garuda's own model loop and need a
provider API key. With only a Claude Code or Codex subscription, use roles
(`--role`), `--runtime`, flows and starters, which run on those harnesses.

## Set up

Docs: [Harness](../harness/index.md#where-settings-live), [Roles](../workflows/roles.md#set-up-roles-with-garuda-init).

```bash
python -m pip install -e .                 # from a clone of the repository
garuda --help
garuda init                                # propose roles in ~/.agent/garuda.yaml
garuda init --model claude=MODEL_ID --yes  # pin a harness's exact model without a prompt
garuda doctor                              # global settings, configuration, harness logins, leases, worktrees
garuda config check --probe                # each role's model, effort and mode, asked of its harness
garuda doctor --recover-project-ids        # after the project key was lost
```

For the native loop only:

```bash
export OPENROUTER_API_KEY=sk-or-...        # default model's key (placeholder)
export GARUDA_MODEL=anthropic/MODEL_ID     # optional: another LiteLLM model
```

`garuda --help` lists public commands; internal process entry points are hidden
from both usage and the command list.

## Use your Claude Code or Codex login

Docs: [External harnesses](../guides/external-harnesses.md), [Roles](../workflows/roles.md).

```bash
garuda run --role coder -t "Add input validation to the signup form"
garuda run --role reviewer --no-edits -t "Explain how errors are reported"
garuda run --runtime claude --check "python -m pytest -q" -t "Fix the failing tests"
garuda run --role coder --harness-mode acceptEdits -t "Rename the helper and update callers"
garuda run --role coder --deadline-sec 1800 -t "Fix the flaky test"
```

`--max-turns`, `--max-run-tokens` and `--max-run-cost-usd` are native-loop
limits and are refused on a harness; use `--deadline-sec`, or step `limits` in
a flow.

## Read and understand (read-only, native loop)

Docs: [Permissions](../harness/permissions.md), [Modes](../harness/modes.md).

```bash
garuda run --mode readonly -t "Explain how this project is organized"
garuda run --agent explore -t "Find where the config file is parsed"
garuda run --agent plan -t "Plan how to add pagination to the list endpoint"
garuda run --agent reviewer --mode readonly -t "Review the changes in review.diff"
```

## Change code (native loop)

Docs: [Run and chat](../harness/run-and-chat.md).

```bash
garuda run -t "Fix the failing test in tests/test_parser.py"
garuda run --mode eval -t "Make the test suite pass"
garuda run --mode rigorous -t "Fix the bug and prove it is fixed"
garuda chat --workspace .
```

## Verify and guard

Docs: [Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks), [Check that a run changed nothing](../harness/workspaces.md#check-that-a-run-changed-nothing).

```bash
garuda run --check "python -m pytest -q" -t "Fix the failing tests"
garuda run --check "npm test" --check "npm run lint" -t "Fix the lint errors"
garuda run --no-edits -t "Explain how errors are reported"
```

## Choose where commands run (native loop)

Docs: [Workspaces and sandboxes](../harness/workspaces.md).

```bash
garuda run --workspace-kind sandbox -t "Run the tests"
garuda run --workspace-kind sandbox --allow-network -t "Install dependencies and run the tests"
garuda run --workspace-kind docker --no-network -t "Run the test suite"
garuda run --workspace-kind docker --docker-image python:3.12 --docker-memory 4g --docker-cpus 4 -t "Run the test suite"
garuda run --workspace /srv/app --workspace-kind remote --docker-host ssh://builder.example -t "Run the test suite"
```

## Limit a run (native loop)

Docs: [Budgets and checks](../harness/budgets-and-checks.md).

```bash
garuda run --deadline-sec 900 -t "Fix the flaky test"
garuda run --max-turns 30 -t "Fix the flaky test"
garuda run --model openrouter/VENDOR/MODEL -t "Fix the flaky test"
garuda run --reasoning-effort high -t "Find the race condition"
garuda run --no-collection -t "Fix the flaky test"
```

## Sessions

Docs: [Sessions](../harness/sessions.md).

```bash
garuda sessions
garuda sessions --limit 20
garuda run --resume latest -t "Continue where you left off"
garuda run --resume 3f2a -t "Continue from that session"
garuda run --name fix-login -t "Fix the login bug"
garuda run -t "Review the change from @fix-login"
garuda run --with fix-login --with add-tests -t "Write the release note"
garuda sessions show fix-login
garuda sessions show latest --json
garuda run --resume latest --all-projects -t "Continue the newest session anywhere"
garuda run --resume fix-login --as claude -t "Finish it on Claude Code"
garuda sessions fork-preview fix-login --at 12 --json
garuda run --fork fix-login --fork-at 12 -t "Try the other approach"   # native sessions only
```

## Background and parallel work

Docs: [Run in the background](../harness/sessions.md#run-in-the-background), [Git worktrees](../harness/workspaces.md#git-worktrees).

```bash
garuda run --bg --name docstrings -t "Add docstrings to src/calc"
garuda run --bg --isolation worktree --name usage-docs -t "Add a Usage section to README.md"
garuda run --isolation auto -t "Fix the flaky test"
garuda sessions cancel docstrings
garuda sessions merge usage-docs --check "python -m pytest -q"
garuda sessions merge usage-docs --into main --image my-checks --check "python -m pytest -q"
garuda sessions remove-worktree usage-docs
garuda approvals list latest
garuda approvals answer latest APPROVAL_ID --allow
garuda approvals answer latest APPROVAL_ID --deny
```

## Agents and memory

Docs: [Agent definitions](../harness/agent-definitions.md), [Memory](../harness/memory.md).

```bash
garuda agent list
garuda agent new docs-writer --from garuda/build --project
garuda agent check docs-writer
garuda agent show docs-writer
garuda agent prompt docs-writer
garuda agent migrate .agent/agents/old-profile.yaml
garuda run --agent docs-writer -t "Update the install section"
garuda run --agent-file ./agents/one-off.yaml -t "Try this definition once"
garuda agent show garuda/build --instruction-sources
garuda memory list
garuda memory review
garuda memory search "retry policy" --limit 3
```

## Roles and flows

Docs: [Roles](../workflows/roles.md), [Defining flows](../workflows/defining-flows.md), [Run, watch and resume](../workflows/run-watch-resume.md).

```bash
garuda config show
garuda config show --json
garuda flow list
garuda flow list --json
garuda config show --flow plan-build-review
garuda config show --flow pair --json
garuda config trust
garuda config migrate
garuda init --project
garuda run --role coder -t "Add input validation to the signup form"
garuda flow run plan-only -t "Plan how to add pagination"
garuda flow run plan-build-review -t "Add a --version flag"
garuda flow run research -t "Compare the EU and US rules for general-purpose AI models"
garuda flow show FLOW_ID
garuda flow show FLOW_ID --json
garuda flow show
garuda flow export FLOW_ID --out trace.jsonl
garuda flow resume FLOW_ID
garuda flow signoff FLOW_ID
garuda flow signoff FLOW_ID --approve --digest SHA256
garuda flow run plan-build-review -t "Add a --version flag" --check "python -m pytest -q"
garuda flow run plan-build-review -t "Add a --version flag" --isolation worktree
garuda flow rollback FLOW_ID --to 2
garuda sessions merge FLOW_ID --check "python -m pytest -q"
```

A step's `limits` (`deadline_min`, `silence_min`, `tool_silence_min`) and
`long_run` are set in `garuda.yaml`; see
[Long-running steps](../workflows/long-running-steps.md#step-limits) and the
[Configuration reference](configuration.md).

## Usage limits and quota recovery

Docs: [Recovery](../workflows/recovery.md), [Scheduled recovery](../features/scheduled-recovery.md), [Usage and limits](../features/usage-and-limits.md).

```bash
garuda recovery enable                     # before starting the flows it should cover
garuda recovery enable --backend launchd   # macOS LaunchAgent instead of cron
garuda recovery status
garuda recovery tick
garuda recovery cancel FLOW_ID
garuda recovery disable
```

A Claude step that hits its usage limit stops the flow with `flow.quota_wait`;
recovery (or a `--check` flow's own process) continues it after the reset.
Without either, run `garuda flow resume FLOW_ID` once the limit has reset.

## Dashboard

Docs: [Web dashboard](../guides/web-dashboard.md).

```bash
garuda web --read-only
garuda web --allow-workspace . --max-permission smart
garuda web --allow-workspace ~/code/api --allow-workspace ~/code/web --port 8790 --no-browser
```

## Automation

Docs: [CI and scripts](../features/ci-and-scripts.md), [Recipes](../features/recipes.md), [SDK](../sdk/index.md), [HTTP and ACP server](../features/http-and-acp-server.md).

`recipe run` and `serve` are native loop.

```bash
garuda run --json -t "List the public functions" > events.jsonl
garuda run --trajectory run.jsonl -t "Fix the failing test"
garuda recipe run fix-and-test.yaml --param issue="Login is case sensitive"
garuda serve --workspace . --port 8765
garuda serve --workspace . --allow-agent reviewer --permission-ceiling readonly
garuda doctor --json
```

## MCP

Docs: [MCP servers](../harness/mcp.md).

```bash
garuda mcp list --no-connect
garuda mcp trust
garuda mcp list
garuda run --mcp-config tools.json -t "Use the issue tracker to find open bugs"
```

## Language servers

Docs: [Language servers](../harness/language-servers.md).

```bash
garuda lsp list
```

## External harnesses

Docs: [External harnesses](../guides/external-harnesses.md), [Routing and handoff](../features/routing-and-handoff.md).

```bash
garuda runtime list
garuda runtime inspect codex
garuda runtime install claude 0.110.1   # needs harnesses.managed_versions
garuda run --runtime claude -t "Add type hints to src/utils.py"
garuda runtime handoff --session latest --to codex
garuda runtime handoff --session latest --to codex --confirm
garuda runtime recover --session latest
garuda runtime reclaim --session latest
garuda runtime resume --session latest -t "Continue natively"   # native loop
garuda runtime support --session latest
garuda runtime support --session latest --select causes,identities --preview
```

`garuda runtime handoff` moves a native session, so it needs a session that
the native loop produced.

## Packaged starters

Docs: [Starters](../workflows/starters.md).

```bash
garuda starter --help
garuda starter list --workspace . --json
garuda starter show plan-change --workspace .
garuda starter run plan-change --goal "Explain reconnect status" --constraints "Keep retry behavior" --workspace . --preview
garuda starter run plan-feedback --feedback "Explain the unavailable state" --workspace . --preview
garuda starter run build-review --goal "Add reconnect status" --workspace . --preview
garuda starter run run-with-role --goal "Add reconnect status" --role coder --check "pytest -q" --workspace . --preview
garuda starter run ask-role --question "Where is reconnect behavior defined?" --workspace . --preview
garuda starter run run-flow --flow plan-only --goal "Explain reconnect status" --workspace . --preview
garuda starter result SESSION --workspace . --json
```

Replace `SESSION` with a full ID or a name from that project. Drop `--preview`
only when ready to start; results and previews never start follow-up work.
Review and acceptance verification are separate. Flow verification is
candidate-bound on supported Linux flows; role `--check` uses its existing
acceptance receipts. In a Linux write-mode dashboard, a ready starter preview
may also expose **Start flow** (flow starters), **Start run** (`run-with-role`) or
**Ask role** (`ask-role`); unsupported run options remain copy-only.

The packaged example command creates a new standalone repository:
`garuda starter example reconnect ./garuda-reconnect-example`.

## Files Garuda reads

| Path | What it is |
|---|---|
| `AGENTS.md` or `GARUDA.md` | Project instructions added to every run |
| `garuda.yaml` at the project root | Project checks, roles and flows (checks and native models apply after `garuda config trust`) |
| `.agent/agents/<name>.yaml` | The project's agents |
| `.agent/skills/<name>/SKILL.md` | Skills |
| `.agent/memory.md` | Project notes you accepted with `garuda memory review` |
| `.agent/mcp.json` | Project MCP servers (start after `garuda mcp trust`) |
| `.agent/tools/*.py` | Python tools (only with `--load-project-tools`) |
| `.agent/settings.yaml` | Project defaults |
| `~/.agent/settings.yaml` | Trusted global settings: models, routing, runtimes, capacity, hooks, trust |
| `~/.agent/garuda.yaml` | Your roles, flows, checks and harness limits |
| `~/.agent/agents/<name>.yaml` | Your agents, for every project |
| `~/.agent/AGENTS.md`, `~/.agent/memory.md` | Your own instructions and accepted notes |
| `~/.agent/mcp.json` | Global MCP servers |
| `~/.agent/sessions/<id>/` | Saved sessions (events, approvals, `worker.log`) |
| `~/.agent/worktrees/` | Worktrees of `--isolation worktree` sessions |
| `~/.agent/usage/` | The usage ledger, one file per month |

## Next steps

- [Feature index](features.md): every feature, whether it needs the native loop or a harness, its docs page and its tutorial.
- [CLI reference](cli.md): every flag and its default.
- [Troubleshooting](troubleshooting.md): what an error or stop code means and what to do.
