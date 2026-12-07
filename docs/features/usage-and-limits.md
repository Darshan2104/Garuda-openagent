# Usage, cost and limits

Garuda records what every run used in a **usage ledger**: which model or
harness ran, token counts, known cost and duration. It also shows the
**limit readings** of your harness subscriptions, lets you **cap spend** on a
native run, and can keep a more detailed **study trace** of what an external
harness did.

## When to use it

- You want to know which models ran this week and what they cost.
- You want to know how close Claude Code or Codex is to its plan limit.
- A native run must not spend more than a fixed budget.
- You want to see what a Claude Code or Codex step actually did, to tune a flow.

## Quick example

```bash
garuda web --read-only
```

Open **Usage** (`#/usage`) and **Providers** (`#/providers`) in the dashboard.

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
| External harness turns | The harness's own usage reports, kept as **snapshots** (latest wins, never summed) until a policy for that adapter version is proven. Recorded after the harness closes, on every outcome, so a failed or cancelled turn keeps the cost its adapter reported |
| Unknown cost | Stays unknown (`null`), never zero |

### Read it

- Dashboard **Usage** page: totals for the last 24 hours, 7 days or 30 days, by
  work type, harness and model, role, origin and project. Native calls,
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

A run that hits a cap ends with `spend_limit`. Dollar caps work on reported
spend; they are not a prepaid maximum. Both are native-loop only: on an
external harness they are refused (`run.acp_limit_unenforceable`). Spend caps
and the settled spend show in `garuda sessions show` and the dashboard.

## Runtime capacity

Limit how many runs of one runtime may be active at once, across every way of
starting one (CLI, SDK, dashboard, server, flow steps and handoffs):

```yaml
# ~/.agent/settings.yaml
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

```yaml
# ~/.agent/settings.yaml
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

- Your provider's billing page is the authority on cost. Garuda reports what
  providers and harnesses told it.
- These statistics are a report. They never choose a harness or model by
  themselves.
- A session killed mid-run is incomplete in the ledger until it is reconciled
  from its event log.

## See also

- [Web dashboard](../guides/web-dashboard.md): the Usage and Providers pages.
- [Diagnostics](diagnostics.md).
- [CLI reference: `garuda run`](../reference/cli.md#garuda-run).
- [Tutorial: see usage, cost and limits](../use-cases/parallel.md#see-usage-cost-and-limits)
  and [study an external harness run](../use-cases/parallel.md#study-an-external-harness-run).
