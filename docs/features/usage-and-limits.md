# Usage, cost and limits

See which models and harnesses your runs used, what they cost, how close a subscription is to its limit, and cap what one native run may spend.

Garuda records what every run used in a **usage ledger**: which model or
harness ran, token counts, known cost and duration. It also shows the
**limit readings** of your harness subscriptions, lets you **cap spend** on a
native run, and can keep a more detailed **study trace** of what an external
harness did.

| You want to | Use | Section |
|---|---|---|
| See what ran and what it cost | Dashboard **Usage** page | [The usage ledger](#the-usage-ledger) |
| See how close a subscription is to its limit | Dashboard **Usage** page; **Providers** to refresh it | [Provider limits](#provider-limits) |
| Stop a native run at a budget | `--max-run-tokens`, `--max-run-cost-usd` | [Spend caps](#spend-caps-on-a-native-run) |
| Limit how many runs are active at once | `capacity:` in `settings.yaml` | [Runtime capacity](#runtime-capacity) |
| See what a Claude Code or Codex step did | `observability.trace_detail` | [Study traces](#study-traces) |

## When to use it

- You want to know which models ran this week and what they cost.
- You want to know how close Claude Code or Codex is to its plan limit.
- A native run must not spend more than a fixed budget.
- You want to see what a Claude Code or Codex step actually did, to tune a flow.

## Quick example

```bash
garuda web --read-only
```

Open the token URL it prints, then **Usage** (`#/usage`) and **Providers**
(`#/providers`). `--read-only` serves history only, so looking changes nothing
and no run can be started from that page.

For one session or one flow, the terminal is enough:

```bash
garuda sessions show latest --json
garuda flow show FLOW_ID --json
```

## The usage ledger

The ledger is one owner-only JSONL file per month under `usage/` in your Garuda
home (normally `~/.agent/usage/YYYY-MM.jsonl`), kept for 13 months. Cleaning up
sessions does not touch it.

It holds **identities and counts only**: session ids, role, origin (run,
subagent, flow, consult), harness, adapter version, exact model id, token
counts, a known cost or `null`, and durations. It never holds task text,
prompts, outputs, tool arguments, account names or paths.

| Source | How it is counted |
|---|---|
| Native calls | Each model call once, as it happens, including summarizer, verifier and other auxiliary calls. Ledger totals equal the session's own metrics |
| External harness turns | The harness's own usage reports, kept as **snapshots** (latest wins, never summed). For an adapter version proven to report each turn (Claude Code 0.110.1), each turn's token counts are also recorded, once. Recorded after the harness closes, on every outcome, so a failed or cancelled turn keeps the cost its adapter reported |
| Unknown cost | Stays unknown (`null`), never zero |

### Cost reported by the harness

Claude Code sends its own estimate of what a session has cost so far. Garuda
shows it as **reported by the harness**. It is not a bill, and it is never added
to the metered cost.

- The figure is a running total, also after the session is resumed. Garuda
  counts only what each report adds, so a resumed session, or one harness
  session shared by two Garuda sessions, is counted once.
- A range counts only what a session added in that range. For a session you
  resumed after a long break, Garuda looks up its earlier cost in every month the
  ledger keeps. If that month is gone, the split into old and new cost is not
  known: the first figure after the break is left out, and the total reads
  **at least** or **unknown**. It can be too low, never too high. Garuda sees
  the gap from the session's own record, so deleting that record as well hides it.
- A session with several harness sessions (after a rotation, for example) adds
  them up.
- A session whose harness gave no cost reads **unknown**. A run that stopped
  before its last cost report reads **at least** the last one.
- Codex reports no cost.

A Claude Code turn's token counts cover its main agent. The work of its own
subagents is in the reported cost, but not in the token counts. A cancelled turn
has no token count, so it reads unknown.

For an external harness session, the model shown is the one the harness
reported running, which can differ from the one the role asked for (Claude
Code runs Sonnet in plan mode when the role names `haiku`). A harness that
reports no model shows the requested one.

### Read it

- Dashboard **Usage** page: one large figure for the last 24 hours, 7 days or 30
  days, the cost, the split by model, your limits and the activity per day.
  Under **Details**: tables by work type, harness and model, role, origin and
  project. See the [dashboard guide](../guides/web-dashboard.md#usage). Native calls,
  harness turns and snapshots are different units and are never added
  together. **Export CSV / JSON** downloads the fixed fields.
- Dashboard HTTP API: `GET /api/usage?range=7d` and
  `GET /api/usage/export?range=7d&format=json` (see
  [Web dashboard: HTTP API](../guides/web-dashboard.md#http-api)).
- One session: `garuda sessions show SESSION --json`; one flow:
  `garuda flow show FLOW_ID --json`, whose `summary.reported_cost_usd` totals the
  harnesses' own reported cost.
- From Python: `result.metadata["usage"]` on a native SDK run (see
  [Run the harness from Python](../sdk/harness.md)).

The CLI has no separate usage command.

## Failed-call usage

A native model call that is retried, or a stream that breaks and falls back,
still keeps the usage the provider reported for each attempt. Each failed call
produces one `model_call_failed` event (never an empty `model_response`), with
a `usage_unknown` list naming fields no attempt reported. The ledger counts
known subtotals once and marks unknown coverage. Views label incomplete cost
as partial or unknown.

Calling a model helper directly, the same facts are on the response or the
raised error:

```python
async def show_usage(model, messages):
    try:
        response = await model.complete(messages)
    except Exception as error:
        print(getattr(error, "usage", {}), getattr(error, "attempt_usage", []))
        raise
    print(response.usage, response.attempt_usage)
```

`usage` is the known subtotal across attempts; `attempt_usage` has one entry
per attempt, such as `{"usage": {"prompt_tokens": 10}, "outcome": "failed"}`.
An attempt with `"usage": {}` is unknown, not free.

## Provider limits

The dashboard **Providers** page has a card per harness and API provider:
installed or not, the last login check and its age, and limit readings with
their source and age.

- A limit reads **unknown** unless Garuda has a proven source for that exact
  version. Codex's rate-limit read is one; Claude Code has no documented
  non-interactive source, so it always reads unknown.
- A reading is **known** for a minute, then **stale**.
- **Refresh** re-runs the documented status reads. It never sends a prompt.
  Reading the page changes nothing.
- Observed use is labelled *through Garuda only*: use outside Garuda draws on
  the same quota.

The **Usage** page shows the last recorded reading of each harness you use. For
Claude Code that is the status and reset time it sends with its usage reports;
it sends no percentage.

A fresh, reached limit is what lets a role's `fallback:` skip a harness; see
[Routing and handoff](routing-and-handoff.md#skip-a-harness-at-its-limit).

## Spend caps on a native run

```bash
garuda run --max-run-tokens 400000 --max-run-cost-usd 2 -t "Refactor the parser"
```

| Flag | Meaning |
|---|---|
| `--max-run-tokens N` | One token budget shared by the main loop, auxiliary calls, collection workers, subagents and consults. Each call reserves before it is sent |
| `--max-run-cost-usd X` | Stop admitting model calls once reported spend reaches X. Unreported cost stops admission unless `--max-run-tokens` is also set |

A run that hits a cap ends with `spend_limit`. Spend caps and the settled
spend show in `garuda sessions show` and the dashboard. Reported spend includes
the cost a provider bills on a streamed call, which is how `garuda run` and
`garuda chat` call the model in a terminal.

!!! warning "A dollar cap is not a prepaid maximum"
    Dollar caps work on the spend providers report. A call in flight when
    the cap is reached can overshoot it. For a model whose cost is not
    reported, set `--max-run-tokens` as well.

!!! note "Native harness only"
    Both flags are refused on an external harness
    (`run.acp_limit_unenforceable`). A Claude Code or Codex run is bounded by
    `--deadline-sec` and by a flow step's `limits` instead; see
    [Step limits](../workflows/long-running-steps.md#step-limits).

### Example: a nightly refactor with a hard budget

Use this when a native run works unattended and you want it to stop, not
overspend:

```bash
garuda run --max-run-tokens 400000 --max-run-cost-usd 2 --deadline-sec 1800 --check "python -m pytest -q" -t "Remove the deprecated parse_v1 function and update its callers"
```

The run ends with `spend_limit` when either cap is reached, and the check
still tells you whether the tests pass on what it changed.

## Runtime capacity

Limit how many runs of one runtime may be active at once, across every way of
starting one (CLI, SDK, dashboard, server, flow steps and handoffs):

```yaml title="~/.agent/settings.yaml"
capacity:
  native: 2
  claude: 1
  codex: 1
```

- A foreground run that finds its runtime full is refused at once
  (`runtime 'native' is at its capacity of 1`).
- Background runs (`garuda run --bg`) wait in a first-in, first-out queue per
  user and runtime (`~/.agent/queue/`) and draw from the same limit. There is no
  separate queue limit.
- A runtime with no entry is not limited. Only your global settings can set
  this. The same ceiling can be written as `harnesses.<id>.max_parallel` in
  your own `garuda.yaml`; when both are set they must agree (`config.conflict`
  otherwise). A project file cannot raise either one. See
  [`harnesses`](../reference/configuration.md#harnesses).
- A runtime alias shares its target's limit and queue.
- Background runs fix their role before they queue. `garuda run --bg` refuses
  a role with a `fallback:` chain (`background.fallback_unbound`); run it in
  the foreground. The worker refuses if the role's runtime or model changed
  while it waited.
- A slot whose owner died stays held until Garuda can prove its processes are
  gone; see [When a run dies](../harness/workspaces.md#when-a-run-dies).

## Study traces

An external harness session keeps a trail in `acp-events.jsonl`. By default it
holds metadata only: ids, tool kinds, statuses, lifecycle, prompt digests and
usage reports, never the harness's messages or tool calls. To study and tune a
flow, opt in to tool detail in your global settings (a project file cannot set
it):

```yaml title="~/.agent/settings.yaml"
observability:
  trace_detail: commands   # metadata (default) | commands
```

With `commands`, each tool call and result also keeps its title, command, up
to five paths it names, the parent tool call when it ran inside a harness
subagent, and the message of an error event. Each field is redacted for
secret patterns and cut to 300 characters (500 for an error message); a cut
field says `truncated`, a scrubbed one `redacted`. Tool output is never kept,
not even a failed call's.

- The level is read when the run starts. The session records it as
  `trace_detail` (`metadata` or `commands`; `null` for native sessions and
  older ones), so a study knows what it can rely on.
- A long trail is rotated at 64 MiB to `acp-events.000001.jsonl`, then
  `000002`, and so on. The newest 8 rotated files are kept. `sessions show`,
  `flow export`, `--trajectory FILE` and the dashboard read every kept file in
  order; a trail that lost its oldest files says `pruned`.

Then `garuda sessions show SESSION --json` includes `approval_summary` (how
many tool calls were refused), `reported_usage`, `acp_session` (the models,
efforts and modes the harness offered), `error` and `trace_detail`; see
[External harness sessions](../harness/sessions.md#external-harness-sessions).
`garuda flow export FLOW_ID --out trace.jsonl` writes every attempt with its
events.

## Limits and gotchas

!!! warning "Your provider's bill is the authority"
    Garuda reports what providers and harnesses told it. Use outside Garuda
    draws on the same subscription quota and is not in the ledger.

- These statistics are a report. They never choose a harness or model by
  themselves.
- A session killed mid-run is incomplete in the ledger until it is reconciled
  from its event log.
- Native calls, harness turns and snapshots are different units. No view adds
  them together.

## Next steps

<div class="grid cards" markdown>

-   :material-monitor-dashboard: **Web dashboard**

    ---

    The Usage and Providers pages, and everything else the dashboard shows.

    [:octicons-arrow-right-24: Open the dashboard guide](../guides/web-dashboard.md)

-   :material-school: **Tutorial: usage, cost and limits**

    ---

    Read the Usage page step by step, then study an external harness run.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/parallel.md#see-usage-cost-and-limits)

-   :material-swap-horizontal: **Skip a harness at its limit**

    ---

    Give a role a `fallback:` so a reached limit moves it to the next harness.

    [:octicons-arrow-right-24: Routing and handoff](routing-and-handoff.md#skip-a-harness-at-its-limit)

-   :material-stethoscope: **Diagnostics**

    ---

    Check logins and setup before a run fails.

    [:octicons-arrow-right-24: Diagnostics](diagnostics.md)

</div>

More: [study an external harness run](../use-cases/parallel.md#study-an-external-harness-run)
and the [`garuda run` flags](../reference/cli.md#garuda-run).
