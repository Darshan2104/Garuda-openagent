# Level 4 · Run work in parallel

<span class="gd-level">Level 4</span> Queue tasks in the background, let two of them edit the same repository without colliding, merge the results only after your checks pass, and watch it all from one place.

**After this level you can:**

- start a task in the background and follow it with `garuda sessions`;
- give each task its own Git worktree and branch;
- merge a worktree's work only after your checks pass in Docker;
- answer approvals from elsewhere, cap runs per runtime, and read usage in the dashboard.

## Before you start

- Garuda is installed and can run a task: with a model for the native harness,
  or as a [role](teams.md#run-a-task-as-a-role) on Claude Code or Codex.
- A Git repository with at least one commit, for the worktree recipes.
- Docker, for `garuda sessions merge`: its checks run only in a container.

```mermaid
flowchart LR
  bg["garuda run --bg<br/>queue and return"] --> wt["--isolation worktree<br/>own branch"]
  wt --> merge["garuda sessions merge<br/>checks in Docker"]
  merge --> ff["git merge --ff-only<br/>you apply it"]
  click bg "#run-a-task-in-the-background"
  click wt "#let-two-tasks-edit-at-once"
  click merge "#check-and-merge-a-worktree-session"
```

## Recipes on this page

| Recipe | Use it when | Command or file |
|---|---|---|
| [Run a task in the background](#run-a-task-in-the-background) | A task takes a while and you want your terminal back | `garuda run --bg --name docstrings -t "…"` |
| [See who owns a session and whether it can be recovered](#see-who-owns-a-session-and-whether-it-can-be-recovered) | A session looks stuck | `garuda sessions show docstrings --json` |
| [Let two tasks edit at once](#let-two-tasks-edit-at-once) | You want a second editing task while one is still working | `garuda run --bg --isolation worktree -t "…"` |
| [Check and merge a worktree session](#check-and-merge-a-worktree-session) | You want a worktree's work only if your checks pass | `garuda sessions merge docstrings --image my-checks --check "…"` |
| [Run a flow in its own worktree](#run-a-flow-in-its-own-worktree) | A flow should edit on its own branch, with checkpoints | `garuda flow run plan-build-review --isolation worktree -t "…"` |
| [Answer an approval from another terminal or the browser](#answer-an-approval-from-another-terminal-or-the-browser) | A session waits on `[y/N]` and you are somewhere else | `garuda approvals list latest` |
| [Limit how many runs happen at once](#limit-how-many-runs-happen-at-once) | You want to cap spend or load on a runtime | `capacity:` in `~/.agent/settings.yaml` |
| [Watch it all in the dashboard](#watch-it-all-in-the-dashboard) | You want every session, approval and result on one page | `garuda web` |
| [See usage, cost and limits](#see-usage-cost-and-limits) | You want to know which models ran and how much they used | `garuda web --read-only`, then **Usage** |
| [Study an external harness run](#study-an-external-harness-run) | You want to see what a Claude Code or Codex step did | `observability.trace_detail: commands` |

## Run a task in the background

<p class="gd-facts">Returns: at once · Follow it with: <code>garuda sessions</code></p>

**Use it when** a task takes a while and you want your terminal back.

```bash
garuda run --bg --name docstrings -t "Add a one-line docstring to every function in src/calc/__init__.py"
garuda sessions
garuda sessions show docstrings
```

```text title="What you should see"
65c48099-dc29-4c8d-8e87-e088d75fae9a
[garuda] queued in the background; follow it with `garuda sessions`, stop it with `garuda sessions cancel 65c48099`

ID         NAME                     STATE      QUEUE    UPDATED                          TASK
65c48099   docstrings               working    -        2026-10-06T09:24:04.512830+00:00 Add a one-line docstring to every function in src/calc/__...
```

The session ID goes to stdout and the `[garuda]` line to stderr, so
`id=$(garuda run --bg …)` captures only the ID.

**What happens**

- The run waits in a queue for a free slot, then a detached worker runs it.
  You can close the terminal. If the runtime or role changes before dispatch,
  the worker records a refusal and retires the queued entry when its original
  admission can be verified. If retirement cannot complete, the worker log keeps
  the refusal reason and the queued entry stays for recovery.
- A session moves through these states:

    ```mermaid
    stateDiagram-v2
      [*] --> queued
      queued --> working: a slot is free
      queued --> cancelled: sessions cancel
      working --> waiting: needs an approval
      waiting --> working
      working --> completed
      working --> failed
      working --> cancelled: sessions cancel
      working --> crashed: worker is gone
    ```

- `garuda sessions show NAME` prints the whole record: state, outcome and
  verification (kept apart), queue position, branch, pending approvals, and
  the flow it belongs to. Add `--json` for scripts.
- The worker's own output is `worker.log` in the session's folder under
  `~/.agent/sessions/`.

**Watch for**

- A background run has nobody to answer approvals, so an action that needs
  one is denied and recorded, as in any headless run.

Stop one with `garuda sessions cancel NAME`. A queued session is removed; a
running one is asked to stop and ends `cancelled`:

```text title="What you should see"
[garuda] removed from the queue before it started
[garuda] asked the running worker to stop
```

A running worker is stopped only after Garuda has matched its recorded
process, so it never signals an unrelated process.

## See who owns a session and whether it can be recovered

<p class="gd-facts">Returns: at once · Changes: nothing</p>

**Use it when** a session looks stuck and you want to know whether it is
waiting, still running, or safe to recover — before you start it again.

```bash
garuda sessions show docstrings --json | jq '.ownership | {owner, waiting: .progress.waiting, reconciliation}'
```

```json title="What you should see"
{
  "owner": {"pid": 48211, "source": "state", "liveness": "dead"},
  "waiting": [],
  "reconciliation": {
    "status": "blocked",
    "blockers": ["workspace_lease_retained"],
    "retained": ["workspace_lease"],
    "path": null,
    "performs_repair": false
  }
}
```

**What happens**

- The `ownership` field joins what separate owners already record: the
  session's owner (`alive`, `dead`, `exited` or `unknown`), its workspace
  leases, its queue entry or claim, its capacity slots, its recorded child
  processes, pending approvals and quota recovery.
- `progress.waiting` says what it waits on: `queue` (with position),
  `quarantine`, `approval` or `quota`.
- `reconciliation.status` is one of `not_needed`, `owner_running`,
  `owner_scheduled` (quota recovery owns it), `blocked`, `unknown` or
  `eligible`. Only `eligible` names a repair path — `garuda runtime recover
  --session ID` — and that command checks every prerequisite again itself.
  When the path lists `releases`, the session's dead owner still holds that
  workspace lease or capacity slot (flow-step slots included), and recovery
  releases it after it proves that no process the owner started survives.
  When quota recovery owns the session (`owner_scheduled`, or `blocked` on a
  quota-recovery state) the path is `garuda recovery status`, which only reports.
- Inspection starts, stops and repairs nothing, and the dashboard's page
  for the run shows the same view and adds no controls.

**Watch for**

- Only `eligible` means there is a repair path. A record Garuda cannot read
  makes the status `unknown`, never `eligible`.

## Let two tasks edit at once

<p class="gd-facts">Changes: a separate Git worktree · Needs: a Git repository with at least one commit</p>

**Use it when** you want a second editing task while another one is still
working, or you want a task's changes on their own branch.

```bash
garuda run --bg --isolation worktree --name docstrings -t "Add docstrings to src/calc"
garuda run --bg --isolation worktree --name usage-docs -t "Add a Usage section to README.md"
```

Each command prints its session ID as above. `garuda sessions show NAME`
names the branch, and the worker log records where it works. A foreground run
(without `--bg`) prints the same at the end:

```text title="What you should see after a foreground run"
[garuda] worked in worktree ~/.agent/worktrees/ad541ef8…/d4f715c3-… on branch garuda/d4f715c3-… (a separate checkout, not a sandbox)
[garuda] uncommitted changes in the source checkout were not carried over
[garuda] to integrate: garuda sessions merge d4f715c3 --check 'COMMAND'
```

**What happens**

- Each session gets its own linked Git worktree on a `garuda/<session ID>`
  branch, under `~/.agent/worktrees/`. Your checkout isn't touched.
- `--isolation auto` uses a worktree only while another session is editing
  the workspace, and edits in place otherwise.

**Watch for**

- The worktree starts from your last commit. Uncommitted changes in your
  checkout are **not** carried over, so commit first if the task needs them.
- Without `--isolation`, a second session that wants to edit the same
  workspace is refused instead of mixing its changes with the first.
- A worktree is a separate place to edit, not confinement: the agent can still
  read and write elsewhere as you.

## Check and merge a worktree session

<p class="gd-facts">Runs checks: in Docker, no network · Changes your checkout: no</p>

**Use it when** a worktree session is done and you want its work, but only if
your checks pass on the merged result.

The checks run in a locked-down container with no network, so use an image
that already has your test tools:

```bash
printf 'FROM python:3.12-slim\nRUN pip install --no-cache-dir pytest\n' | docker build -t my-checks -
garuda sessions merge docstrings --image my-checks --check "python -m pytest -q -p no:cacheprovider"
```

```text title="What you should see"
[garuda] check passed in Docker: python -m pytest -q -p no:cacheprovider
[garuda] integration commit 275404d5… published as refs/garuda/integration/65c48099-…
[garuda] to apply it, with master checked out:
  git -C /path/to/project merge --ff-only 275404d5…
```

Apply it yourself, then clean up:

```bash
git merge --ff-only 275404d5…
garuda sessions remove-worktree docstrings
```

**What happens**

1. Garuda snapshots the worktree, including uncommitted edits, into a commit.
2. It previews the merge into your current branch (or `--into BRANCH`) and
   refuses on conflicts.
3. It runs every `--check` (at least one is required) in Docker against the
   merged tree: mounted read-only, no network, not root, no Docker socket. A
   check that changes the tree doesn't count. No Docker means no merge; a check
   on the host is never used instead.
4. It publishes `refs/garuda/integration/<session>` and prints the
   fast-forward command. Your checkout and branches are never changed for
   you.

The default image is `python:3.12-slim`, and `--timeout` (seconds, default
600) bounds each check.

**Watch for**

- No Docker means no merge; a check on the host is never used instead.
- The merge refuses on conflicts with your current branch.
- `remove-worktree` refuses while the work is unpublished
  (`worktree.unmerged: … holds work that was never published; merge it or pass --force`);
  `--force` removes it anyway.

## Run a flow in its own worktree

<p class="gd-facts">Changes: a separate Git worktree · Records: a checkpoint after every step attempt</p>

**Use it when** a multi-step flow should edit on its own branch, and you want
to be able to go back to the files as an earlier step left them.

```bash
garuda flow run plan-build-review --isolation worktree -t "Implement median(values)"
garuda flow show latest
garuda flow rollback FLOW_ID --to 1
```

```text title="What you should see"
[garuda] plan (attempt 1): done
[garuda] build (attempt 1): done
…
[garuda] flow worked in worktree ~/.agent/worktrees/ad541ef8…/3af27275-… on branch garuda/3af27275-…; your checkout is unchanged (a separate checkout, not a sandbox)
[garuda] to integrate: garuda sessions merge 3af27275 --check 'COMMAND'

  checkpoint 1: plan attempt 1; 3e266b2448b4; 2026-12-05T19:18:27+00:00
  checkpoint 2: build attempt 1; 23c30b8fa241; 2026-12-05T19:18:30+00:00

[garuda] restored ~/.agent/worktrees/ad541ef8…/3af27275-… to checkpoint 1; the state before it is checkpoint 3 (`garuda flow rollback 3af27275 --to 3` undoes this)
```

**What happens**

- `--isolation worktree` (or `isolation: worktree` in the flow's definition)
  runs every step in one worktree made from your last commit. `--isolation
  shared` overrides a flow's own setting; there is no `auto` for flows.
- At the end of every step attempt Garuda commits the worktree's full state to
  a private ref, `refs/garuda/<flow>/<n>`. `garuda flow show` lists the
  checkpoints; your branch, index and HEAD are never touched.
- `garuda flow rollback FLOW --to N` restores the worktree's files to
  checkpoint N, only while the flow isn't running. The state it replaced
  becomes a new checkpoint, so a rollback can be undone.
- Integrate the result with `garuda sessions merge FLOW --check COMMAND`, as
  for a worktree session above.

**Watch for**

- A flow that ran in your checkout refuses a rollback with
  `flow.rollback_shared`.
- A running or quarantined flow refuses to merge
  (`integration.flow_unsettled`), and a flow run with `--check` merges only
  after its checks passed (`integration.flow_unverified`).
- A dashboard start runs only in the shared checkout; a flow that sets
  `isolation: worktree` runs from the terminal.

More in [Worktree flows and checkpoints](../workflows/long-running-steps.md#worktree-isolation-and-checkpoints).

## Answer an approval from another terminal or the browser

<p class="gd-facts">Works while: a <code>garuda chat</code> or dashboard prompt is waiting</p>

**Use it when** an interactive session is waiting on `[y/N]` and you're
somewhere else.

```bash
garuda approvals list latest
garuda approvals answer latest apr-1-1791279590045-9f3c2a1b --allow --digest 5e0c…
```

```text title="What you should see"
apr-1-1791279590045-9f3c2a1b  approval   bash({'command': 'chmod +x scripts/test.sh'})  digest=5e0c…
[garuda] answered apr-1-1791279590045-9f3c2a1b: allow (the session decides once; a late or mismatched answer is a denial)
```

**What happens**

- While a prompt waits, the request is also published to the session's
  `approvals/` folder. The terminal, the dashboard's **Approvals** page
  (`#/inbox`) and `garuda approvals answer` race to answer it; the first answer
  counts and the rest lose.
- An answer is bound to that exact request. A replayed, edited, expired or
  late answer is a denial. If the run that asked has exited, the answer is
  refused (`approval.owner_gone`, exit 2) because nothing would act on it, and
  `garuda approvals list` marks the request `owner gone`;
  `garuda runtime recover --session S` withdraws it. Ctrl-C or SIGTERM of
  `garuda run` withdraws its own parked approval, records the session
  `cancelled` with the reason and exits 130 or 143. Pass `--digest` to refuse if the pending request
  is no longer the one you listed; the dashboard sends the same binding.
- The terminal, a dashboard chat card and a file answer are all rechecked
  when they arrive: if the run's permission ceiling changed while the ask was
  pending, an allow becomes a denial.
- The session records every outcome as `approval:<id>` with the request
  digest, the ceiling fingerprint and its source, the expiry, and how it was
  answered. A timeout, a closed dashboard tab (`disconnected`) and a cancelled
  run (`cancelled`) are recorded as themselves, not as a "no".
- Cancelling a turn disconnects the asks waiting at that moment and denies any
  ask the turn still makes before its boundary, recorded as `cancelled`, so
  these requests do not wait out the five-minute timeout.
- `--deny` refuses.

**Watch for**

- An unanswered request times out after five minutes and is denied.
- `garuda run` and `--bg` runs don't wait: their approvals are denied as soon
  as they're asked, so there is nothing to answer.
- If the run that asked has exited, the answer is refused
  (`approval.owner_gone`).

??? note "Approvals from an ACP editor"

    The same audit covers Garuda's native runtime and its own ACP server. An ACP
    editor can answer the pending `approvalId` using `session/approve`; it may also
    echo the `request_digest` from `session/request_permission`. The broker binds an
    id-only answer to the live request in that session and rechecks its ceiling and
    expiry. Unknown, foreign, replayed or mismatched answers refuse and leave a
    separate denial observation in the bounded decision trail. A legacy callback
    without a broker request also refuses. If an editor replies with a stale or
    mismatched `request_digest`, the server records the refusal and denies the
    request it sent, whether the editor tried to allow or deny it. The prompt then
    proceeds without waiting out the timeout.

    For example, cancel an ACP prompt while its first `write_file` request is waiting:

    ```json
    {"jsonrpc":"2.0","id":3,"method":"session/cancel","params":{"sessionId":"YOUR_SESSION_ID"}}
    ```

    If that turn attempts a second ASK before reaching its boundary, it is denied
    and recorded as `cancelled` without another editor prompt. The original prompt
    returns `stopReason: cancelled`; neither write receives permission.

??? note "Read the decision trail after a run"

    To inspect recent ordinary tool decisions and refused answers after a run, read
    the bounded decision trail with Garuda’s session store from the host installation:

    ```python
    import json
    from garuda.core.sessions import SessionStore

    store = SessionStore()
    directory = store.session_dir(store.resolve("latest")) / "decision-audit"
    for name in ("previous.jsonl", "current.jsonl"):
        path = directory / name
        if path.exists():
            for line in path.read_text().splitlines():
                print(json.loads(line))
    ```

    In this trail, a tool allowed by policy has an observation such as
    `{"outcome":"allow","action":"read_file","via":"policy",
    "policy_source":"mode","policy_mode":"smart"}` (other existing identity and
    timestamp fields are retained). A denied path rule reports, for example,
    `policy_source: path-rule:deny:0`; the index refers to the effective rule list.
    Each decision has one record, including reauthorization after a hook rewrite.
    These records omit tool arguments, create no approval prompt or inbox file, and
    preserve the policy’s allow/deny result even when an observation cannot be
    written (a warning is logged). Two segments retain at most 2 MiB of recent
    observations; rotation discards older entries, so missing history is unknown.
    The trail only ever creates `decision-audit/` inside an existing session
    directory: an observation written after the session was deleted is dropped with
    a warning rather than recreating the session as an orphan. Parked approvals keep
    their existing durable metadata and inbox records; a failure to persist their
    authoritative decision still refuses a grant.

??? note "When an editor request ends"

    An editor request also ends when another channel answers, the approval times
    out, or the turn is cancelled. A client error denies the pending request; a
    late editor reply is ignored and cannot reopen the decision or end the server.

## Limit how many runs happen at once

<p class="gd-facts">Configured in: <code>~/.agent/settings.yaml</code> (global only)</p>

**Use it when** you want to cap spend or load on a runtime, across every way
of starting a run.

```yaml title="~/.agent/settings.yaml"
capacity:
  native: 2
  claude: 1
```

```text title="What garuda sessions shows"
ID         NAME                     STATE      QUEUE    UPDATED                          TASK
32283b4d   readme-badges            working    -        2026-10-06T10:08:43.117402+00:00 Add a short 'Usage' section
c2222609   typo-pass                queued     #1       2026-10-06T10:08:42.905113+00:00 Fix any typos in README.md
```

**What happens**

- Background runs wait in a first-in, first-out queue per runtime until a slot
  frees up (`#1` is next).
- The limit covers the CLI, SDK, dashboard, `garuda serve` and handoffs.

**Watch for**

- A foreground run that finds its runtime full is refused at once:
  `runtime 'claude' is at its capacity of 1 (32283b4d-… reserved)`.
- A runtime with no entry isn't limited, and a project file can't set one.

## Watch it all in the dashboard

<p class="gd-facts">Opens: a local web page · Binds to: loopback only</p>

**Use it when** several sessions run at once and you want their state,
approvals and results on one page.

```bash
garuda web
```

**What happens**

| Page | What you see |
|---|---|
| **Home** (`#/`) | Where it opens: what needs you, what is working now (a flow's current step), today's totals and what finished last. |
| **Start** (`#/start`) | Your flows, the packaged starters and chat. |
| **Activity** (`#/activity`) | Every run in one list: its state, what waits for you, and **Stop** for a background run. A run's page streams live events and, for a flow, shows its steps, its review and a **Picture** of the whole flow. |
| **Activity**, then **Numbers** (`#/runs`) | Metrics of what each agent did, with charts of tokens, duration and cost per run. |
| **Approvals** (`#/inbox`, a button in the top bar) | Every waiting approval, with Allow and Deny. |
| **Usage** (`#/usage`) | Tokens, cost and limits. |
| **Connections** (`#/connections`) | Every harness with its login, and **Log in** and **Log out** where the vendor has a command. **Setup** (`#/setup`), **Providers** and **Runtimes** open from here: your roles, flows and agents with a fix for each problem, limit readings, and runtime health, handoffs and recovery. |

`garuda web --read-only` shows the same pages without Stop, Allow or Deny
buttons. More in the [Web dashboard guide](../guides/web-dashboard.md).

## See usage, cost and limits

<p class="gd-facts">Data: Garuda's usage ledger · Never: prompts, outputs or account names</p>

**Use it when** you want to know which models ran, how much they used, and
how close a subscription is to its limit.

```bash
garuda web --read-only
```

Open **Usage** (`#/usage`), and **Providers** (`#/providers`) under **Connections**.

**What happens**

- **Usage** shows what you used in the last 24 hours, 7 days or 30 days, what it
  cost, the split by model and your limits. **Details and export** has the
  tables by work type, harness and model, role and project, and the CSV and
  JSON export. Native
  calls, external-harness turns and snapshots are different units and are
  never added together. An unknown price reads *unknown*, never zero.
- **Providers** has a card per harness and API provider: installed or not, the
  last login check, and limit readings with their source and age. A limit
  Garuda can't read from a documented source reads *unknown*. **Refresh**
  re-reads the status without sending a prompt.
  A partially known cost window shows the known subtotal and the number of
  unpriced records.
- A run's own page lists, under **Details**, the **models used** for that run, and **consults** if
  it asked other roles questions.
- The ledger is one owner-only file per month in `~/.agent/usage/`, kept for
  13 months. It holds identities and counts only.

**Watch for**

- An unknown price or limit reads *unknown*, never zero: check your
  provider's own page for the bill.

More in [Usage, cost and limits](../features/usage-and-limits.md).

## Study an external harness run

<p class="gd-facts">Data: the session's trail and record · Never: tool output, messages or secrets</p>

**Use it when** you want to see what a Claude Code or Codex step actually did, to
find where a workflow wasted turns or was blocked.

```yaml title="~/.agent/settings.yaml"
observability:
  trace_detail: commands
```

```bash
garuda sessions show latest --json
```

**What happens**

- Each tool call in the session's `acp-events.jsonl` now keeps its title, command,
  the paths it names and, inside a harness subagent, its parent call; a failed
  call keeps its error message. Every field is redacted and bounded.
- `approval_summary` says how many tool calls were refused, so a run that was
  blocked is not mistaken for one that did the work.
- `reported_usage` is the cost the harness reported; `acp_session` the models,
  efforts and modes it offered; `error` why a failed run stopped.
- `trace_detail` is the level the trail was kept at (`metadata` or `commands`),
  so you know whether the tool detail above can be there; `null` for a session
  recorded before Garuda kept it.

## Next steps

<div class="grid cards" markdown>

-   :material-account-group-outline: **Level 5 · Build a team of roles**

    ---

    Give each kind of work its own harness and model.

    [:octicons-arrow-right-24: Next level](teams.md)

-   :material-source-branch: **Worktree sessions**

    ---

    Worktree sessions, merges and recovery in depth.

    [:octicons-arrow-right-24: Read](../harness/sessions.md#worktree-sessions)

-   :material-monitor-dashboard: **Web dashboard**

    ---

    Everything the dashboard shows.

    [:octicons-arrow-right-24: Read](../guides/web-dashboard.md)

-   :material-chart-box-outline: **Usage, cost and limits**

    ---

    The usage ledger, known and unknown cost, and limit readings.

    [:octicons-arrow-right-24: Read](../features/usage-and-limits.md)

</div>
