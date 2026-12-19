# HTTP service and ACP server

Let another program or an editor use Garuda's native agent, over HTTP or over the Agent Client Protocol.

Garuda can serve its native harness to other programs in two ways:

- `garuda serve` is a JSON-RPC 2.0 service over HTTP. A client submits a task,
  polls it and reads the result.
- `python -m garuda.acp.server` makes Garuda the **agent** side of an Agent
  Client Protocol (ACP) session over stdio, so an ACP-capable editor can use
  Garuda's native agent.

Both run Garuda's native harness and need a provider API key. Neither runs flows
or external harnesses. (Garuda is also an ACP *client*: that is how it drives
Claude Code and Codex. See [Connecting harnesses over ACP](../guides/external-harnesses.md).)

## When to use it

- An editor plugin, a service or a program in another language needs to submit
  native tasks: use `garuda serve`.
- An editor that speaks ACP should use Garuda as its agent: use the ACP server.
- From Python, the [SDK](../sdk/index.md) is simpler than either.

## Before you start

- A provider API key: both servers run the native harness.
- For `garuda serve`: a long random bearer token for anything other than a
  quick local try.
- For the ACP server: an editor that can start an ACP agent command.

## Quick example: HTTP

```bash
export GARUDA_SERVE_TOKEN=replace-with-a-long-random-string
garuda serve --workspace . --port 8765
```

From another shell:

```bash
curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":1,"method":"submit","params":{"task":"Summarize this repository","mode":"readonly"}}'
```

```json title="What you should see"
{"jsonrpc": "2.0", "id": 1, "result": {"job_id": "…", "state": "queued", "session_id": "…"}}
```

Poll the job, then read its result, with the `job_id` you got back:

```bash
curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":2,"method":"status","params":{"job_id":"JOB_ID"}}'
curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":3,"method":"result","params":{"job_id":"JOB_ID"}}'
```

`result` answers `ready: false` until the job is done, then carries
`final_message`.

## Example: follow a job's events from a script

Use this when a service submits a task and shows progress while it runs. Ask
for `events` with the `cursor` from the previous reply, starting at `0`:

```bash
curl -s http://127.0.0.1:8765/ -H "Authorization: Bearer $GARUDA_SERVE_TOKEN" \
  -d '{"jsonrpc":"2.0","id":4,"method":"events","params":{"job_id":"JOB_ID","cursor":0}}'
```

The reply has the new `events`, the next `cursor`, the job's `state` and
`done`. Stop polling when `done` is `true`, then call `result`.

## `garuda serve` options

| Flag | Default | Use |
|---|---|---|
| `--host HOST` | `127.0.0.1` | Address to bind. A non-loopback host needs a token |
| `--port PORT` | `8765` | Port |
| `--token TOKEN` | `GARUDA_SERVE_TOKEN` | Bearer token required on every request. On loopback without one, Garuda generates a token and prints it once |
| `--workspace DIR` | `.` | Workspace jobs run in |
| `--workspace-kind KIND` | `local` | `local`, `sandbox`, `tmux`, `docker` or `remote` |
| `--docker-image`, `--docker-host` | | For `docker` and `remote` |
| `--agent NAME` | `build` | Default agent for requests |
| `--allow-agent NAME` | any | An agent a request may select (repeatable). Others refuse with `agent.not_allowed` |
| `--permission-ceiling MODE` | that of `--agent` | Loosest permission mode (`readonly`, `smart`, `auto`, `yolo`) a requested agent may have |
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | | Model selection, as for `garuda run` |
| `--agents-dir DIR`, `--mcp-config PATH` | | As for `garuda run` |
| `--max-jobs N` | `4` | Concurrent `submit` jobs |
| `--model-max-concurrency N` | `0` (no cap) | Concurrent model calls per provider across jobs |

## Methods

Send a POST with a JSON-RPC 2.0 body. A request without an `id` is a
notification: it runs and the reply is an empty HTTP 204.

| Method | Params | Returns |
|---|---|---|
| `health` | none | `status`, `version` |
| `submit` | `task`; optional `agent`, `mode`, `workspace`, `workspace_kind`, `model`, `resume` | `job_id`, `state`, `session_id` |
| `status` | `job_id` | `job_id`, `state`, `done`, `success`, `session_id`, `turns`, `error`, `event_count` |
| `events` | `job_id`, optional `cursor` | `events` since `cursor`, the next `cursor`, `state`, `done` |
| `result` | `job_id` | `ready: false` until done; then `state`, `success`, `final_message`, `turns`, `session_id`, `error`, `events` |
| `cancel` | `job_id` | `cancelling`, `state` |
| `run` | as `submit` | Runs and waits: `success`, `final_message`, `turns`, `session_id`, `events` |
| `jobs` | none | `jobs`: `job_id`, `state`, `task` |
| `sessions` | optional `limit` (default 20) | `sessions`: saved sessions; `unreadable_sessions`: `count` and `ids` of damaged records that were skipped, as `garuda sessions --json` reports them |
| `list_agents` | optional `agents_dir` | Agent profiles |
| `runtime_list`, `runtime_inspect` | `runtime` for inspect | Runtime health records |
| `runtime_handoff` | `session`, `target`, optional `confirm` | A handoff preview, or the handoff run with `confirm: true`; a refused handoff is an error response (`data.code`), never `acknowledged` |
| `runtime_recover` | `session` | The recovery classification |
| `runtime_support` | `session`, optional `categories`, `mode` (`support`, `preview` or `export`) | A redacted support bundle |

A job's `state` is `queued`, `running`, `succeeded`, `failed` or `cancelled`.
`status.success` is `null` while the job is queued or running and for a
cancelled job. A run that finished unsuccessfully (turn budget, deadline, model
error) is `failed`, and `error` carries the stop reason.

Bad input is refused before any job exists, with JSON-RPC error `-32602` and
the same codes `garuda run` uses in `error.data.code`: `task.missing`,
`workspace.missing`, `workspace.not_directory`, `agent.not_found`,
`session.not_found`, `model.invalid`, `mode.invalid`, plus
`agent.inline_over_http` (a request may name an agent, never send a
definition), `agent.not_allowed` and `serve.launch_override_refused`. An
unknown method is `-32601`.

Parameters are checked for type as well. An `events` `cursor` that is negative
or not an integer is refused with `-32602` (`params.cursor must be an integer
>= 0`), so a poll never re-delivers events.

## Safety

!!! warning "An authenticated caller can run commands on this machine"
    Anyone with the bearer token can submit tasks that edit files and run
    commands in the workspace. Keep the default loopback address unless you
    need otherwise, and narrow what a request may ask for with `--allow-agent`
    and `--permission-ceiling`.

- Requests with a browser `Origin` header and requests without the bearer
  token get HTTP 401, checked before the body is read.
- Bodies are capped at 32 MiB. At most 32 authenticated requests are served
  at once; more get HTTP 503.
- With `--allow-agent` or `--permission-ceiling` set, requests cannot change
  `workspace`, `workspace_kind`, `docker_host`, `docker_image`, `agents_dir` or
  `mcp_config` (`serve.launch_override_refused`). Without either, an
  authenticated caller can.

```bash
garuda serve --workspace . --agent build --allow-agent build --allow-agent reviewer --permission-ceiling smart
```

## ACP server

```bash
python -m garuda.acp.server --workspace /path/to/workspace
```

| Flag | Default | Use |
|---|---|---|
| `--workspace DIR` | `.` | Workspace the agent works in |
| `--driver NAME` | `native` | `native` runs the real loop; `echo` is a test double that answers `done: <prompt>` without a model |
| `--listen` | | Refused: the server is stdio only |

Point your editor's ACP agent command at it. The server answers `initialize`
(protocol version `1`), `session/new`, `session/prompt`, `session/cancel` and
`session/approve`, and sends `session/update` notifications and
`session/request_permission` requests to the editor. Only a JSON `true` in
`approved` allows a request.

One exchange, captured from the `echo` driver (one JSON object per line):

```text
→ {"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":1}}
← {"jsonrpc":"2.0","id":1,"result":{"protocolVersion":1,"agentCapabilities":{"families":["edit","terminal","mcp","approval"],"mediated":["edit","terminal","mcp","approval"],"sandbox":false}}}
→ {"jsonrpc":"2.0","id":2,"method":"session/new","params":{}}
← {"jsonrpc":"2.0","id":2,"result":{"sessionId":"garuda-67f32914d058"}}
→ {"jsonrpc":"2.0","id":3,"method":"session/prompt","params":{"sessionId":"garuda-67f32914d058","prompt":[{"type":"text","text":"hello"}]}}
← {"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"garuda-67f32914d058","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"done: hello"}}}}
← {"jsonrpc":"2.0","id":3,"result":{"stopReason":"end_turn"}}
```

A prompt may hold `text` and `resource_link` blocks. Garuda renders each link
as one line with its name and URI and does not read the linked resource.
Image, audio and embedded-context blocks are refused before the turn starts. A
turn that fails sends an `error` update and a JSON-RPC error instead of
`end_turn`; a cancelled turn ends with `stopReason: cancelled`. Frames are
newline-delimited, up to 16 MiB each; a malformed or oversized frame ends the
server with exit code 2.

## Limits and gotchas

!!! note "Native harness only"
    Both servers run only the native harness. To serve flows, call the CLI (see
    [CI and scripts](ci-and-scripts.md)) or start them from the
    [web dashboard](../guides/web-dashboard.md).

- `garuda serve` is not the dashboard. The dashboard has its own HTTP API; see
  [Web dashboard: HTTP API](../guides/web-dashboard.md#http-api).
- Neither server confines the agent. Choose `--workspace-kind docker` for
  untrusted work.

## Next steps

<div class="grid cards" markdown>

-   :material-school: **Tutorial: call Garuda over HTTP**

    ---

    Start the service, submit a job and read its result.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/automate.md#call-garuda-over-http)

-   :material-application-edit-outline: **Tutorial: use Garuda from an ACP editor**

    ---

    Point an editor's agent command at the ACP server.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/advanced.md#use-garuda-from-an-acp-editor)

-   :material-shield-lock-outline: **Permissions**

    ---

    What the permission modes a request may ask for allow and deny.

    [:octicons-arrow-right-24: Permissions](../harness/permissions.md)

-   :material-language-python: **Python SDK**

    ---

    The simpler way in when your program is written in Python.

    [:octicons-arrow-right-24: SDK](../sdk/index.md)

</div>

More: [Run and chat](../harness/run-and-chat.md) and the
[`garuda serve` flags](../reference/cli.md#garuda-serve).
