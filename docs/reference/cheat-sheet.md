# Cheat sheet

Every everyday command on one page, grouped by what you want to do and ready to copy.

Run the commands from your project directory, or add `--workspace /path/to/project`.
New to Garuda? Start with the [Quickstart](../overview/quickstart.md). Every
command here is checked against the real CLI; the [CLI reference](cli.md) has
every flag and its default.

!!! note "Native harness or your subscription"

    Rows marked **native** run Garuda's own model loop and need a provider API
    key or a local model. With only a Claude Code or Codex subscription, use
    `--runtime`, roles (`--role`), flows and starters: they run on those
    harnesses and need no API key.

| I want to | Go to |
|---|---|
| Install, log in and check the setup | [Set up](#set-up) |
| Run one agent on a task | [Run one agent](#run-one-agent) |
| Run several roles: plan, build, review | [Run a workflow](#run-a-workflow) |
| See what ran, continue it, answer it | [Watch and resume](#watch-and-resume) |
| Change roles, agents, memory, MCP servers | [Configure](#configure) |
| Find out why something failed | [Diagnose](#diagnose) |
| Use the dashboard, HTTP, scripts | [Interfaces and automation](#interfaces-and-automation) |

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

| Command | What it does |
|---|---|
| `garuda --version` | Print the installed version |
| `garuda init --flows plan-build-review` | Also propose every role that packaged flow needs |
| `garuda init --flows all --yes` | Propose roles and opt-in settings for every packaged flow, without a prompt |
| `garuda init --project` | Propose the project's checks from its marker files |

For the native harness only:

```bash
export OPENROUTER_API_KEY=sk-or-...        # default model's key (placeholder)
export GARUDA_MODEL=anthropic/MODEL_ID     # optional: another LiteLLM model
```

`garuda --help` lists public commands; internal process entry points are hidden
from both usage and the command list.

## Run one agent

Docs: [Run and chat](../harness/run-and-chat.md), [External harnesses](../guides/external-harnesses.md), [Roles](../workflows/roles.md).

=== "Native harness"

    | Command | What it does |
    |---|---|
    | `garuda run -t "Fix the failing test in tests/test_parser.py"` | Run one task and edit the workspace |
    | `garuda chat --workspace .` | Talk to the agent, with `y/N` permission prompts |
    | `garuda run --mode readonly -t "Explain how this project is organized"` | Read and answer; change nothing |
    | `garuda run --agent explore -t "Find where the config file is parsed"` | Use the packaged `explore` agent |
    | `garuda run --agent plan -t "Plan how to add pagination to the list endpoint"` | Write a plan without editing |
    | `garuda run --agent reviewer --mode readonly -t "Review the changes in review.diff"` | Review with the packaged `reviewer` agent |
    | `garuda run --mode eval -t "Make the test suite pass"` | Run with the full completion gates |
    | `garuda run --mode rigorous -t "Fix the bug and prove it is fixed"` | Run with the strictest gates |
    | `garuda run --model openrouter/VENDOR/MODEL -t "Fix the flaky test"` | Pick the model for this run |
    | `garuda run --reasoning-effort high -t "Find the race condition"` | Ask for more thinking |
    | `garuda run --no-collection -t "Fix the flaky test"` | Turn the collection model off for this run |

=== "Claude Code"

    | Command | What it does |
    |---|---|
    | `garuda run --runtime claude -t "Add type hints to src/utils.py"` | Run one task on your Claude Code login |
    | `garuda run --runtime claude --check "python -m pytest -q" -t "Fix the failing tests"` | Run it, then run the check |
    | `garuda run --role coder -t "Add input validation to the signup form"` | Run as the `coder` role from `garuda.yaml` |
    | `garuda run --role coder --harness-mode acceptEdits -t "Rename the helper and update callers"` | Run the role in a Claude Code mode for this run |
    | `garuda run --role reviewer --no-edits -t "Explain how errors are reported"` | Read-only run; output is withheld if the workspace changed |

=== "Codex"

    | Command | What it does |
    |---|---|
    | `garuda run --runtime codex -t "Add type hints to src/utils.py"` | Run one task on your Codex login |
    | `garuda run --runtime codex --check "python -m pytest -q" -t "Fix the failing tests"` | Run it, then run the check |
    | `garuda run --role coder -t "Add input validation to the signup form"` | Run as the `coder` role from `garuda.yaml` |
    | `garuda run --role coder --harness-mode read-only -t "Explain how errors are reported"` | Run the role in a Codex mode for this run |
    | `garuda run --role coder --deadline-sec 1800 -t "Fix the flaky test"` | Stop the turn after 30 minutes |

### Verify and guard

Docs: [Acceptance checks](../harness/budgets-and-checks.md#acceptance-checks), [Check that a run changed nothing](../harness/workspaces.md#check-that-a-run-changed-nothing).

| Command | What it does |
|---|---|
| `garuda run --check "python -m pytest -q" -t "Fix the failing tests"` | Run an acceptance check after the session |
| `garuda run --check "npm test" --check "npm run lint" -t "Fix the lint errors"` | Run several checks |
| `garuda run --no-edits -t "Explain how errors are reported"` | Read-only run, compared afterwards; exit 3 if the workspace changed |

### Limit a run

Docs: [Budgets and checks](../harness/budgets-and-checks.md).

| Command | What it does |
|---|---|
| `garuda run --deadline-sec 900 -t "Fix the flaky test"` | Wall-clock budget; works on every harness |
| `garuda run --max-turns 30 -t "Fix the flaky test"` | Turn limit (**native**) |
| `garuda run --max-run-tokens 200000 -t "Fix the flaky test"` | Token budget for the whole run tree (**native**) |
| `garuda run --max-run-cost-usd 2 -t "Fix the flaky test"` | Stop admitting model calls at this spend (**native**) |

`--max-turns`, `--max-run-tokens` and `--max-run-cost-usd` are refused on an
external harness; use `--deadline-sec`, or step `limits` in a flow.

### Choose where commands run

Docs: [Workspaces and sandboxes](../harness/workspaces.md). These workspace kinds are **native**; an external harness runs in a `local` workspace.

| Command | What it does |
|---|---|
| `garuda run --workspace-kind sandbox -t "Run the tests"` | Run tools in the OS sandbox, without network |
| `garuda run --workspace-kind sandbox --allow-network -t "Install dependencies and run the tests"` | Sandbox with network |
| `garuda run --workspace-kind docker --no-network -t "Run the test suite"` | Run tools in a container without network |
| `garuda run --workspace-kind docker --docker-image python:3.12 --docker-memory 4g --docker-cpus 4 -t "Run the test suite"` | Choose the image and its limits |
| `garuda run --workspace /srv/app --workspace-kind remote --docker-host ssh://builder.example -t "Run the test suite"` | Run in a container on a remote Docker host |
| `garuda run --workspace-kind container --container my-dev -t "Run the test suite"` | Act inside a container that is already running |

### Work in parallel and in the background

Docs: [Run in the background](../harness/sessions.md#run-in-the-background), [Git worktrees](../harness/workspaces.md#git-worktrees).

| Command | What it does |
|---|---|
| `garuda run --bg --name docstrings -t "Add docstrings to src/calc"` | Queue the run and return at once |
| `garuda run --bg --isolation worktree --name usage-docs -t "Add a Usage section to README.md"` | Background run in its own Git worktree |
| `garuda run --isolation auto -t "Fix the flaky test"` | Use a worktree only while another session edits |
| `garuda sessions cancel docstrings` | Stop a queued or running background session |
| `garuda sessions merge usage-docs --check "python -m pytest -q"` | Check the worktree's work merged, in Docker, and publish it as a ref |
| `garuda sessions merge usage-docs --into main --image my-checks --check "python -m pytest -q"` | Choose the destination branch and the check image |
| `garuda sessions remove-worktree usage-docs` | Remove the worktree once its work is published |

## Run a workflow

Docs: [Roles](../workflows/roles.md), [Defining flows](../workflows/defining-flows.md), [Dynamic workflows](../workflows/orchestrate.md), [Starters](../workflows/starters.md).

A workflow (a flow) runs several roles in order, each on the harness its role
names. The packaged `plan-build-review` plans, builds and reviews one change.

| Command | What it does |
|---|---|
| `garuda flow list` | The flows you can run here, with their roles |
| `garuda flow list --json` | The same as JSON |
| `garuda flow new "Plan it, build it, then have another agent review it"` | Describe a workflow; it is drafted, checked, shown, and added after your yes |
| `garuda flow skill --install claude` | Teach Claude Code (or `codex`, `garuda`) to write flows |
| `garuda config show --flow plan-build-review` | Print one flow, to copy into your `garuda.yaml` |
| `garuda config show --flow pair --json` | The same as JSON |
| `garuda flow run plan-only -t "Plan how to add pagination"` | Plan only; nothing is edited |
| `garuda flow run plan-build-review -t "Add a --version flag"` | Plan, build and review |
| `garuda flow run plan-build-review -t "Add a --version flag" --check "python -m pytest -q"` | A checked flow: the check runs before the workspace is released (Linux only) |
| `garuda flow run plan-build-review -t "Add a --version flag" --isolation worktree` | Run in the flow's own Git worktree, with checkpoints |
| `garuda flow run plan-build-review -f task.md` | Read the task from a file |
| `garuda flow run research -t "Compare the EU and US rules for general-purpose AI models"` | A lead delegates research to parallel workers |
| `garuda init --flows orchestrate --model claude=sonnet --model claude=opus` | Propose the roles of the packaged dynamic workflow, after you turn on `flows.orchestrate` |
| `garuda flow run orchestrate -t "Add a --json flag to export, with tests and docs"` | A dynamic workflow: a lead splits the task between a coder, a tester and a writer |

Dynamic workflows need `flows: {orchestrate: true}` in `~/.agent/settings.yaml`;
see [Dynamic workflows](../workflows/orchestrate.md) or follow
[the tutorial](../use-cases/dynamic-workflow.md).

A step's `limits` (`deadline_min`, `silence_min`, `tool_silence_min`) and
`long_run` are set in `garuda.yaml`; see
[Long-running steps](../workflows/long-running-steps.md#step-limits) and the
[Configuration reference](configuration.md).

### Packaged starters

A starter previews and starts a packaged journey without writing a flow.

| Command | What it does |
|---|---|
| `garuda starter --help` | The starter subcommands |
| `garuda starter list --workspace . --json` | The starters and whether your configuration can run each |
| `garuda starter show plan-change --workspace .` | One starter's fields and readiness |
| `garuda starter run plan-change --goal "Explain reconnect status" --constraints "Keep retry behavior" --workspace . --preview` | Preview a plan for a change |
| `garuda starter run plan-feedback --feedback "Explain the unavailable state" --workspace . --preview` | Preview a plan from feedback |
| `garuda starter run build-review --goal "Add reconnect status" --workspace . --preview` | Preview build and review |
| `garuda starter run run-with-role --goal "Add reconnect status" --role coder --check "pytest -q" --workspace . --preview` | Preview one role's run with a check |
| `garuda starter run ask-role --question "Where is reconnect behavior defined?" --workspace . --preview` | Preview a question to a role |
| `garuda starter run run-flow --flow plan-only --goal "Explain reconnect status" --workspace . --preview` | Preview any flow by name |
| `garuda starter result SESSION --workspace . --json` | Read a starter session's stored evidence |
| `garuda starter example reconnect ./garuda-reconnect-example` | Create the packaged example project in a new directory |

Replace `SESSION` with a full ID or a name from that project. Drop `--preview`
only when ready to start; results and previews never start follow-up work.
Review and acceptance verification are separate. Flow verification is
candidate-bound on supported Linux flows; role `--check` uses its existing
acceptance receipts. In a Linux write-mode dashboard, a ready starter preview
may also expose **Start flow** (flow starters), **Start run** (`run-with-role`) or
**Ask role** (`ask-role`); unsupported run options remain copy-only.

## Watch and resume

Docs: [Sessions](../harness/sessions.md), [Run, watch and resume](../workflows/run-watch-resume.md), [Recovery](../workflows/recovery.md).

### Sessions

| Command | What it does |
|---|---|
| `garuda sessions` | This project's recent sessions |
| `garuda sessions --limit 20` | Choose how many to list |
| `garuda sessions show fix-login` | One session in full |
| `garuda sessions show latest --json` | The exact record as JSON |
| `garuda run --name fix-login -t "Fix the login bug"` | Name a session to find it later |
| `garuda run --resume latest -t "Continue where you left off"` | Continue the newest session |
| `garuda run --resume 3f2a -t "Continue from that session"` | Continue by id prefix |
| `garuda run --resume latest --all-projects -t "Continue the newest session anywhere"` | Take the newest session from any project |
| `garuda run --resume fix-login --as claude -t "Finish it on Claude Code"` | Continue on another runtime, from the session's brief |
| `garuda run -t "Review the change from @fix-login"` | Attach another session's brief with `@name` |
| `garuda run --with fix-login --with add-tests -t "Write the release note"` | Attach several briefs |
| `garuda sessions fork-preview fix-login --at 12 --json` | Check a context fork without starting it (**native**) |
| `garuda run --fork fix-login --fork-at 12 -t "Try the other approach"` | Fork an earlier point of a session's context (**native**) |
| `garuda sessions cleanup-workers SESSION` | Retire the settled editing-worker repositories of a parent session |
| `garuda sessions discard-worker SESSION CANDIDATE` | Discard one orphaned editing-worker repository |

### Flows

| Command | What it does |
|---|---|
| `garuda flow show` | Recent flow sessions, newest first |
| `garuda flow show latest` | Steps, attempts, outputs and, for a stopped flow, its stop code |
| `garuda flow show FLOW_ID --json` | The whole trajectory as JSON |
| `garuda flow export FLOW_ID --out trace.jsonl` | Write the trajectory as JSONL |
| `garuda flow resume FLOW_ID` | Continue a stopped flow after its last finished step |
| `garuda flow signoff FLOW_ID` | Show the artifact a sign-off step waits on |
| `garuda flow signoff FLOW_ID --approve --digest SHA256` | Approve exactly that artifact |
| `garuda flow signoff FLOW_ID --reject --note "Keep the old flag working"` | Reject it and send a note back |
| `garuda flow rollback FLOW_ID --to 2` | Restore a worktree flow's files to checkpoint 2 |
| `garuda sessions merge FLOW_ID --check "python -m pytest -q"` | Check and publish a worktree flow's work as a ref |
| `garuda flow publish FLOW_ID` | Push an approved worktree flow and open a pull request (needs `publish.enabled`) |
| `garuda flow follow FLOW_ID --once` | Poll the pull request once and run at most one round |
| `garuda notify test` | Send a test event to your `notify` sinks |

### Triggers

Docs: [Triggers](../features/triggers.md).

| Command | What it does |
|---|---|
| `garuda triggers test nightly-audit` | Show what a trigger would run, and start nothing |
| `garuda triggers enable` | Turn on the triggers in your `settings.yaml` |
| `garuda triggers list` | Each trigger, its next run and its last result |
| `garuda triggers run nightly-audit` | Start one now |
| `garuda triggers history nightly-audit` | Its runs and skipped events, newest first |
| `garuda triggers pause nightly-audit` | Stop one; `garuda triggers resume nightly-audit` turns it on again |
| `garuda triggers disable` | Turn all of them off |
| `garuda triggers serve` | Receive webhooks on this computer, for triggers with `on: {webhook: {}}` |
| `garuda triggers webhook ci-failed` | Print a webhook trigger's address; the first time, make its secret |

### Approvals

| Command | What it does |
|---|---|
| `garuda approvals list latest` | The approvals a running session has parked |
| `garuda approvals answer latest APPROVAL_ID --allow` | Allow one request |
| `garuda approvals answer latest APPROVAL_ID --deny` | Refuse one request |

### Usage limits and quota recovery

Docs: [Scheduled recovery](../features/scheduled-recovery.md), [Usage and limits](../features/usage-and-limits.md).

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

## Configure

Docs: [Configuration reference](configuration.md), [Agent definitions](../harness/agent-definitions.md), [Memory](../harness/memory.md), [MCP servers](../harness/mcp.md), [Language servers](../harness/language-servers.md).

| Command | What it does |
|---|---|
| `garuda config show` | The effective `garuda.yaml` and where each value came from |
| `garuda config show --json` | The same as JSON, with provenance and withheld keys |
| `garuda config check` | Check each role and fallback; print advice about your flows |
| `garuda config trust` | Review and trust this project's `garuda.yaml` |
| `garuda config migrate` | Preview a user `garuda.yaml` built from `settings.yaml` |
| `garuda agent list` | Every agent and where it comes from |
| `garuda agent new docs-writer --from garuda/build --project` | Write a new agent definition into the project |
| `garuda agent check docs-writer` | Every diagnostic for an agent, with a fix |
| `garuda agent show docs-writer` | Each effective field and its source |
| `garuda agent show garuda/build --instruction-sources` | Which instruction files load, and which are shadowed |
| `garuda agent prompt docs-writer` | The system prompt, section by section, with sizes |
| `garuda agent migrate .agent/agents/old-profile.yaml` | Preview a legacy profile as a version 1 definition |
| `garuda run --agent docs-writer -t "Update the install section"` | Run with your agent (**native**) |
| `garuda run --agent-file ./agents/one-off.yaml -t "Try this definition once"` | Run a definition file once (**native**) |
| `garuda memory list` | Note proposals waiting for review |
| `garuda memory review` | Accept, edit or reject each proposal |
| `garuda memory search "retry policy" --limit 3` | Search accepted notes |
| `garuda mcp list --no-connect` | Configured MCP servers, without connecting |
| `garuda mcp list` | The servers and each one's tools |
| `garuda mcp trust` | Review and trust the project's MCP servers |
| `garuda run --mcp-config tools.json -t "Use the issue tracker to find open bugs"` | Use one MCP config for this run (**native**) |
| `garuda lsp list` | The configured language servers |

## Diagnose

Docs: [Troubleshooting](troubleshooting.md), [External harnesses](../guides/external-harnesses.md), [Routing and handoff](../features/routing-and-handoff.md).

| Command | What it does |
|---|---|
| `garuda doctor` | Check settings, configuration, harness logins, leases and worktrees |
| `garuda doctor --runtime codex --json` | Also check one harness; print JSON |
| `garuda runtime list` | Configured runtimes with their health |
| `garuda runtime inspect codex` | One runtime: executable, version, login and quota |
| `garuda runtime install claude 0.110.1` | Install and pin a harness version (needs `harnesses.managed_versions`) |
| `garuda runtime recover --session latest` | Classify a session and release what a dead owner left behind |
| `garuda runtime reclaim --session latest` | Return a handed-off session to native |
| `garuda runtime handoff --session latest --to codex` | Preview handing a native session to a harness |
| `garuda runtime handoff --session latest --to codex --confirm` | Execute the handoff |
| `garuda runtime resume --session latest -t "Continue natively"` | Resume a native session (**native**) |
| `garuda runtime support --session latest` | A redacted support bundle |
| `garuda runtime support --session latest --select causes,identities --preview` | Preview a smaller selection before exporting it |

`garuda runtime handoff` moves a native session, so it needs a session that
the native harness produced.

## Interfaces and automation

Docs: [Web dashboard](../guides/web-dashboard.md), [CI and scripts](../features/ci-and-scripts.md), [Recipes](../features/recipes.md), [SDK](../sdk/index.md), [HTTP and ACP server](../features/http-and-acp-server.md).

| Command | What it does |
|---|---|
| `garuda web --read-only` | Open the dashboard to browse the run history |
| `garuda web --allow-workspace . --max-permission smart` | A dashboard that can also start flows and conversations |
| `garuda web --allow-workspace ~/code/api --allow-workspace ~/code/web --port 8790 --no-browser` | Several workspaces, another port, no browser window |
| `garuda run --json -t "List the public functions" > events.jsonl` | Save the run's events as JSONL |
| `garuda run --trajectory run.jsonl -t "Fix the failing test"` | Also save the trajectory to a file |
| `garuda recipe run fix-and-test.yaml --param issue="Login is case sensitive"` | Run a multi-step recipe (**native**) |
| `garuda serve --workspace . --port 8765` | The JSON-RPC job service (**native**) |
| `garuda serve --workspace . --allow-agent reviewer --permission-ceiling readonly` | Limit which agent and permissions a request may use |
| `garuda eval dual-model report --help` | Options of the offline paired-trial report |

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

<div class="grid cards" markdown>

-   :material-view-list: **Feature index**

    ---

    Every feature, what it needs, its docs page and its tutorial.

    [:octicons-arrow-right-24: Browse features](features.md)

-   :material-console: **CLI reference**

    ---

    Every flag and its default.

    [:octicons-arrow-right-24: Look up a command](cli.md)

-   :material-lifebuoy: **Troubleshooting**

    ---

    What an error or stop code means and what to do.

    [:octicons-arrow-right-24: Find a code](troubleshooting.md)

</div>
