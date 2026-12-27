# Start and drive a flow from the dashboard

`garuda web` serves a local dashboard. From its **Flows** page (under **Start**) you can start
a flow from your `garuda.yaml`, watch each step live, answer the approvals its
steps ask for, and resume the flow if it stops. This example's flow is a
Sonnet coder reviewed by an Opus reviewer whose change requests come to the
dashboard for you to answer.

## Prerequisites

- Claude Code set up as in [single-agent-claude](../single-agent-claude/README.md).
- Linux to start flows from the dashboard. On macOS the Flows page is
  copy-only: it shows the `garuda flow run` command to paste in a terminal.
- A browser on the same machine, or an SSH port forward (below).

## Set up

```bash
mkdir -p ~/.agent
cp -n examples/dashboard-flow/garuda.yaml ~/.agent/garuda.yaml
garuda config check --probe
garuda starter example reconnect ~/garuda-reconnect
```

## Start the dashboard

```bash
garuda web --allow-workspace ~/garuda-reconnect --max-permission auto
```

It prints a link with a one-time token, such as
`http://127.0.0.1:8787/#t=...`, and opens it. Open that exact link; without the
token every request is refused.

- `--allow-workspace` (repeatable) lists the directories the dashboard may
  start work in; the page picks one by index, never by a typed path.
- `--max-permission auto` is needed because the coder has `permissions: auto`.
  With the default (`smart`) the flow is refused as
  `starter.permission_exceeds_ceiling` and offered as a command to copy.
- The dashboard listens on `127.0.0.1` only. From another machine, start it
  with `--no-browser`, run `ssh -L 8787:127.0.0.1:8787 HOST`, and open the
  printed link locally.

## Drive the flow

1. **Connections**: check that Claude Code shows as installed and logged in.
2. **Start**, then **Flows**: pick the `~/garuda-reconnect` workspace and open
   `dashboard-build`. The card lists its steps and roles and whether it can
   start here.
3. Type the **Task** (for example "Add observable
   disconnected/reconnecting/connected status to RetryClient, with tests").
   Optionally add **Sources** and **Explicit checks**, one per line, such as
   `python -m pytest -q`.
4. **Preview**, then **Start flow**. The browser opens the flow's own page,
   which follows each step.
5. When the reviewer asks to run or change something, the request appears on
   that page and on the **Approvals** page. **Allow** or **Deny** it within 5
   minutes; no answer counts as a denial.
6. When the flow ends, its page shows each step, the review and the
   verification. `garuda flow show latest` prints the same in a terminal.
7. If the flow stops (a failed step, a usage limit, or Ctrl-C on
   `garuda web`), open it from **Activity** and press **Resume**. A dashboard-started
   flow is resumed only from the dashboard: `garuda flow resume` refuses it
   with `flow.operation_managed`.

A flow with `isolation: worktree` cannot start from the dashboard, and one with a
parallel group, or with `retries` together with checks, starts only when
`approvals.owned_shapes: true` is set in your user `garuda.yaml`. Otherwise the
card says why and offers the `garuda flow run` command instead.

## Expected result

From a run started through the dashboard's HTTP API on the fake harness (the
same calls the Flows page makes): the start was admitted (`201`, `status:
admitted`, `flow_state: running`) and the operation turned `terminal` when the
flow ended. Then, in a terminal:

```text
$ garuda flow show latest
flow dashboard-build: completed
  review of build: approved; packet coverage: complete
  build (attempt 1): done; outputs: patch; claude/sonnet; 10.7s
  review (attempt 1): done; outputs: review; claude/opus; 16.7s
  measured 2 of 2 attempts: 2 session(s); ...

$ garuda flow resume latest
Error: flow.operation_managed: flow 9f40bab5-... was started from the dashboard, so only the
dashboard's owned flow gateway resumes it ...: press Resume on its session page, ...
```

## What about `garuda serve`?

`garuda serve` is a separate JSON-RPC service for scripts and editors. Its
jobs run Garuda's native agent and need a provider API key; it cannot start
flows or external harnesses. To script a flow, call `garuda flow run` or the
dashboard's HTTP API
([HTTP API](../../docs/guides/web-dashboard.md#http-api)).

## Verified

Config validated with `garuda config check --probe`. A dashboard was started
on the fake harness and the flow was started and followed to completion
through `POST /api/scenarios/preview`, `POST /api/scenarios/start` and
`GET /api/scenario-operations/<id>`; `tests/test_examples.py` runs the same
flow from the CLI. The clicks above were not driven in a browser.
