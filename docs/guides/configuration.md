# Configure models, harnesses and roles

This guide is for anyone setting Garuda up for real work: choosing an API key
or a subscription harness, picking models, naming roles and flows in
`garuda.yaml`, and deciding what a project may change. It explains each task
with examples; every `garuda.yaml` key, with its type, default and range, is in
the [Configuration reference](../reference/configuration.md).

| To… | Read |
|---|---|
| Decide between an API key and a subscription harness | [API key or subscription](#api-key-or-subscription) |
| Pick the native loop's model | [Models](#models) |
| Name harnesses, models and roles; build flows | [Roles and flows: garuda.yaml](#roles-and-flows-garudayaml) |
| Choose what a harness may do without asking | [A role's harness mode](#a-roles-harness-mode) and [Commands a flow step may run without you](#commands-a-flow-step-may-run-without-you) |
| Keep a run going when a harness is missing or out of quota | [Fallbacks](#fallbacks) |
| Limit parallel runs | [Runtime capacity](#runtime-capacity) |
| Pick a runtime automatically | [Initial runtime selection](#initial-runtime-selection) |
| Add MCP servers, hooks or reminders (native loop) | [MCP](#mcp), [Permissions and hooks](#permissions-and-hooks) |

!!! abstract "At a glance"
    - **Global** settings in `~/.agent/settings.yaml` are trusted: models,
      collection, routing, runtimes, and the switches that allow project code.
    - **Project** settings under `.agent/` can't enable Python tools or hooks,
      trust their own routing rules, or define runtime commands. They can
      still pick permissive profiles, start MCP server commands, and turn on
      collection.
    - Command-line flags beat profiles, which beat run-mode presets, which beat
      configuration defaults.

## Where settings live

| File | Scope | Holds |
|---|---|---|
| `~/.agent/settings.yaml` | All projects, trusted | Models and bindings, collection, routing, runtime manifests, `trust_project_hooks`, `load_project_tools`, `agents.project_ceiling`, `capacity` |
| `~/.agent/mcp.json` | All projects, trusted | MCP servers, including per-tool `tool_effects` |
| `.agent/settings.yaml` | One project | Project defaults, proposed routing rules, `runtime_refs` aliases, classifier opt-out |
| `.agent/mcp.json` | One project | Project MCP servers (`tool_effects` here is ignored) |
| `.agent/agents/`, `.agent/skills/` | One project | Agent definitions and skills |
| `AGENTS.md` or `GARUDA.md` | One project | Instructions added to every run |

Set `GARUDA_GLOBAL_SETTINGS` to read global settings from another path.

```mermaid
flowchart LR
  subgraph trusted["Trusted: your home directory"]
    g["~/.agent/settings.yaml<br/>~/.agent/mcp.json"]
  end
  subgraph project["Untrusted: the repository"]
    p[".agent/ and AGENTS.md"]
  end
  g -- "can allow" --> hooks["Project hooks and Python tools"]
  g -- "can trust" --> routes["Project routing rules"]
  p -- "proposes, cannot self-authorize" --> hooks
  p -- "proposes" --> routes
```

## API key or subscription

A run uses Garuda's own **native** model loop or an **external harness**
(Claude Code, Codex, OpenCode and others) over ACP. Only the native loop needs
a provider API key.

| Runs on | Needs | Settings that apply |
|---|---|---|
| Native: `--runtime native`, a role with `harness: native`, and a plain `garuda run` with no role, runtime or routing rule | A provider API key for its model (`openrouter/...` models need an OpenRouter key) | Everything on this page, including [models](#models), collection, the routing classifier, hooks, reminders, MCP servers and every [agent definition](agents.md) field |
| External harness: a role with `harness: claude`, `codex`, `opencode`, ..., or `--runtime claude` | The harness CLI installed and logged in with your own account or subscription ([External harnesses](external-harnesses.md)); no API key | [`garuda.yaml`](#roles-and-flows-garudayaml) roles, flows, checks, step `limits`, `long_run`, worktree isolation, `harness_mode`, `approvals.allow`, fallbacks, confinement and [capacity](#runtime-capacity), plus an agent's effort, permission mode and appended instructions |

Settings hooks, reminders, collection and Garuda's MCP servers apply to native
runs only: an external harness keeps its own prompt, tools, MCP servers and
settings. The routing classifier is itself a model call, so it needs a key
too. To work without an API key, give your `garuda.yaml` a `defaults.role` on
an external harness, or pass `--role NAME` or `--runtime claude`.

## Project home

Garuda discovers project configuration in `.agent/`; `.garuda/` remains a
backwards-compatible alias.

```text
.agent/
├── agents/       # agent definitions (YAML or agent.md)
├── skills/       # <name>/SKILL.md
├── tools/        # opt-in Python tools
├── mcp.json      # project MCP servers
└── settings.yaml # project defaults
```

Root project memory (`AGENTS.md`, `GARUDA.md`) must not self-authorize project
tools or hooks; those trust decisions live in global settings. Recipes for each
file are in [Level 3 · Teach it your project](../use-cases/customize.md).

## Models

Set `GARUDA_MODEL`, or pass `--model provider/model` for one run. The provider
credential must match the model. LiteLLM handles inference routing, retries,
prompt caching, streaming, and reasoning settings.

The reasoning model is resolved in this order, first match wins:

1. `--model` or `--reasoning-model` on the command line;
2. `GARUDA_REASONING_MODEL`, then the older `GARUDA_MODEL`;
3. model bindings: one chosen explicitly through the SDK's `model_binding`,
   then the profile's, the project's, and global settings';
4. the built-in default, `openrouter/deepseek/deepseek-v4-flash-0731`.

The optional collection model follows the same order with
`--collection-model` and `GARUDA_COLLECTION_MODEL`. The `[garuda] reasoning=…`
line at startup names the model and where it came from.

A model you name is used exactly, even when it is the built-in default's own
string: `--model openrouter/deepseek/deepseek-v4-flash-0731` beats your
bindings and `GARUDA_MODEL`, and with no `OPENROUTER_API_KEY` it is refused
rather than replaced by a local binding. Name no model to let the bindings
decide. The SDK (`SoftwareAgent`, `Conversation`), `garuda serve` and
`garuda web` (`--web-model`) follow the same rule: their model defaults to
unset (`None`), not to the built-in.

A model named by `--model`, a model environment variable, a role's `model_id`
or the dashboard chat resolves through the `models:` aliases of your global
`settings.yaml`: an alias name uses that alias, and a provider string equal to
an alias's `model` uses that alias too, with its `api_base`, `timeout_sec` and
limits. Two aliases that send the same model string to different `api_base`
values are ambiguous, and the run is refused until you name one alias.

### Local OpenAI-compatible models

A local server such as `mlx_lm.server`, llama.cpp's server, vLLM or LM Studio
needs no provider key. Point an alias at it with `api_base` in the global
`~/.agent/settings.yaml` (a project file may not set `api_base`) and make it
the default binding:

```yaml
# ~/.agent/settings.yaml
models:
  local:
    model: openai/qwen3.5-4b-mlx-4bit   # openai/ = the OpenAI-compatible API
    api_base: http://127.0.0.1:8080/v1
    timeout_sec: 900
model_bindings:
  local:
    reasoning: local
model_bindings_default: local
```

`garuda run`, `garuda chat`, native roles, the SDK and dashboard chat then call
`http://127.0.0.1:8080/v1` with no `OPENAI_API_BASE` or `OPENAI_API_KEY`
exported. When the provider's key variable is unset, Garuda sends a fixed
placeholder key to that endpoint (a local server ignores it). Without the
`model_bindings` default, select the alias by name: `--model local`, a role's
`model_id: local` (or the alias's own `openai/…` string), or **local** in the
dashboard's Chat model picker.

### Credentials

Before any request, Garuda checks that the selected native model can be
called: its provider's key variable is set (`OPENROUTER_API_KEY` for the
default model, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` and so on), or its alias
names an `api_base`. Otherwise every entry point refuses with
`model.credential_missing`, naming the missing variable and the ways out: set
the key, configure a local model alias as above, or run a Claude or Codex role
from Starters or Flows. No request is sent. A provider outside Garuda's key
table (for example Bedrock or Vertex, which use cloud credentials) is not
checked. A subscription login is never a native-loop credential: models on
LiteLLM's `chatgpt/` and `github_copilot/` providers are refused.

### Bounded collection model

A bound collection model does nothing unless collection is enabled. Global
settings set the default; a profile or project `collection:` block can
restate `enabled`, `profile`, and `handoff`, but numeric budgets may only
narrow the global ceiling.

- The reasoning model stays the controller and must explicitly call
  `delegate_collection`.
- The worker can't edit the workspace or complete the parent task.
- `--no-collection` removes the role and its tool entirely.

```yaml
# ~/.agent/settings.yaml
models:
  strong:
    model: openrouter/example/reasoning
  fast-reader:
    model: openrouter/example/fast-reader
model_bindings:
  default:
    reasoning: strong
    collection: fast-reader
model_bindings_default: default
collection:
  enabled: true
  profile: explore
  handoff: brief            # brief or none; full is rejected
  budget:
    max_jobs_per_run: 8
    max_parallel_jobs: 3
    max_turns_per_job: 12
    max_tokens_per_job: 30000
```

How a collection job behaves:

- It gets its own collection-model context and event log.
- A `brief` handoff contains the bounded working-state card and referenced
  buffer pointers, not the parent transcript.
- Requests may narrow workspace paths and web-source URL prefixes. Evidence
  outside those scopes, or pointing at a missing buffer, is rejected.
- The parent receives a bounded JSON report. The full child trace is stored
  under the parent session's `subagents/` directory.
- If an ordinary attempt ends after gathering evidence, Garuda makes one
  terminal-only attempt with only `submit_collection` available. The same
  report and evidence validation applies.

The non-mutating toolkit and path checks are guardrails. Use a read-only mount
or an isolated snapshot when strict write confinement is required.

## Model transports

!!! note "For contributors"
    Direct transports join `garuda/model/transports.py` only with all six
    admission artifacts: a vendor-support citation (https, public docs), a
    capability declaration, a test double, an opt-in integration test, cost
    semantics where unknown stays unknown, and migration notes. Private
    endpoints, reverse-engineered subscription paths, and copied OAuth material
    are never admissible. Subscription-backed agents stay behind ACP runtimes
    instead.

## MCP

Garuda resolves `.agent/mcp.json` or YAML, `.garuda/` compatibility files,
`.cursor/mcp.json`, and global `~/.agent/mcp.json`.

- A server from a project file (including `.cursor/mcp.json`) starts only after
  you trust it with `garuda mcp trust`. The grant covers that exact entry and
  identified repository launch files, in that repository. Attached option paths,
  `-r`/`--require`/`--import`/`--loader` values and local Python `-m` modules are
  bound. Scripts bind their containing directory trees, and packages bind their
  trees, with the same 4,096-entry limit. Enumeration/hash failures refuse trust.
  `__pycache__`, `.pyc` and `.pyo` are excluded; project Python launches disable
  bytecode writes and use a Garuda-owned cache outside the repository to ignore
  planted repository caches. Stdio servers start in the workspace root.
  Sourceless repository bytecode and Python flags that override cache isolation
  refuse launch; provide source and keep the cache controls enabled.
  Code-loading environment variables (including `NODE_OPTIONS`, `PYTHONPATH`,
  `PYTHONSTARTUP`, `PYTHONHOME`, `LD_PRELOAD`, `LD_LIBRARY_PATH`, `DYLD_*`,
  `RUBYOPT`, `PERL5OPT`, `JAVA_TOOL_OPTIONS`), package runners, and unresolved
  code/path operands are labelled **code not pinned** with reasons before consent,
  stored with `code_pinned: false`, and warned about at trust checks. Such a grant
  covers configuration and identified files only. Installed dependencies and
  dynamic imports are outside this static binding. Older MCP grants require
  review again after the binding revision, with an explicit update notice.
  Consent names the bound trees; one unbindable server does not skip later entries.
  Untrusted servers are
  skipped with `agent.untrusted_project_code`, and a profile that requires one
  refuses. `--mcp-config FILE` and the global file are yours and need no grant.
- Project and global servers merge by default; trusted project entries win name
  collisions. `GARUDA_MCP_MERGE=0` turns merging off.
- Above the direct-tool threshold (`GARUDA_MCP_MAX_DIRECT_TOOLS`), Garuda
  exposes lazy `search_tool` and `use_tool` meta-tools.
- `--mcp-config FILE` picks an explicit config for one run.
- Servers start together behind one startup barrier (60 seconds). An entry with
  `"required": true` must be ready by then or the run refuses before any prompt
  work; a value other than `true`/`false` counts as required. Optional servers
  (the default) that fail are skipped, and `garuda mcp list` shows each server's
  state and reason. An untrusted project server marked required also refuses.
  Malformed required entries refuse before launch with a bounded named error,
  which `garuda mcp list` reports as `mcp.config_invalid`; malformed optional
  entries remain isolated and are skipped. A config file that does not parse
  (one trailing comma is enough), or whose `mcpServers`, `servers` or top level
  has the wrong shape, refuses the run and `garuda mcp list` (exit 2,
  `mcp.config_invalid`) instead of loading no servers: Garuda cannot tell
  whether it declares a required one. An empty file still means no servers.
- A stdio server whose process exits is relaunched up to 3 times per run with
  backoff (a server that keeps exiting after it reconnects ends failed), only while its entry is unchanged and, for a project server, still trusted.
  A call in flight when it exited fails and is never replayed; the run keeps
  the tools it admitted at startup. Remote (HTTP/SSE) servers are not
  reconnected. Each run records the per-server states as `mcp_servers` in the
  session's `meta.json`.

```bash
garuda mcp list --no-connect
garuda mcp list
garuda run -t "Use the issue tracker" --mcp-config custom-mcp.json
```

Collection workers treat MCP tools as effect-unknown by default. You can
authorize one exact remote tool for collection in the **global**
`~/.agent/mcp.json` entry. The same `tool_effects` key in project configuration
is ignored, so a repository can't grant its own tools collection authority.

```json
{
  "mcpServers": {
    "docs": {
      "command": "docs-mcp",
      "tool_effects": {
        "fetch_document": "read_only"
      }
    }
  }
}
```

This declaration is a trusted guardrail assertion, not confinement or proof
about the remote implementation. Side-effecting and unknown tools stay
unavailable to collection workers, and lazy `use_tool` calls re-check the
selected tool.

Resource and prompt access is separately opt-in: add
`"context_access": ["resources", "prompts"]` to the exact server's **global**
entry (either interface can be enabled alone). This grants the generated context
tool a trusted read-only effect through the same MCP authority path. Project
entries, including project overrides of global names, cannot grant or inherit
this access. The default remains tools only. See the
[resource and prompt example](../use-cases/customize.md#read-mcp-resources-and-prompts)
for calls, bounds and unsupported capabilities.

## Initial runtime selection

`garuda run` picks the runtime a session starts on from the first source that
applies:

```mermaid
flowchart LR
  a["--runtime ID"] --> b["Trusted global rule"] --> c["Project rule<br/>if trust_project_routes"] --> d["Classifier<br/>if enabled"] --> e["default_runtime"] --> f["native"]
```

Naming a runtime with `--runtime`, including `--runtime native`, pins it. Omit
the flag to let the later sources choose.
Global rules, defaults, project-route trust, and the classifier live in
`~/.agent/settings.yaml`:

```yaml
# ~/.agent/settings.yaml
routing:
  default_runtime: native
  fallback_runtime: native
  trust_project_routes: false
  rules:
    - id: readonly-review
      priority: 100
      runtime: codex
      when:
        agents: [reviewer]
        modes: [readonly]
        marker_files: [pyproject.toml]
```

- Every non-empty condition in a rule must match. Higher priority wins, then
  declaration order.
- Rules can match agent, mode, tags, required capabilities, workspace kind,
  permission ceiling, language, marker files, bounded task text, and paths.
- Unknown or executable-shaped fields fail closed.
- A project may propose declarative rules in `.agent/settings.yaml`. They are
  only recommendations unless global settings set
  `trust_project_routes: true`. Project rules can't contain task regular
  expressions or runtime commands.

### Classifier

The classifier is consulted only when no explicit choice or rule selects a
runtime:

```yaml
# ~/.agent/settings.yaml
routing:
  default_runtime: native
  classifier:
    enabled: true
    model_role: collection        # or reasoning
    allow_reasoning_fallback: false
    minimum_confidence: 0.75
    candidates: [native, codex]   # omit to offer every configured runtime
    max_output_tokens: 256
    timeout_sec: 20
    on_failure: default
```

- **Input:** the task text, agent, mode, language and marker-file names, and
  the approved candidates with their capabilities. No tools and no file
  contents.
- **Output:** revalidated. An invalid, low-confidence, incapable, or timed-out
  answer uses `default_runtime`.
- **Model:** the `collection` model of the global default binding (or the alias
  named by `model_binding`). Without one, classification is skipped unless
  `allow_reasoning_fallback` is true. It is also skipped when no model binding
  is configured at all.
- **Cost:** one attempt, with thinking and reasoning settings dropped so
  `max_output_tokens` holds.
- **Project opt-out:** `.agent/settings.yaml` may only disable it, with
  `routing: {classifier: false}`.

See [External harnesses](external-harnesses.md#route-the-initial-runtime) for
runtime discovery and execution behavior.

## Permissions and hooks

Use profile permission rules as guardrails, and a Docker workspace when you
need a real confinement boundary. Project hooks and project Python tools stay
opt-in because cloned repository code must not self-authorize execution:

```yaml
# ~/.agent/settings.yaml
trust_project_hooks: true
load_project_tools: true
```

Hooks are shell commands that receive a JSON event on stdin. A `before_tool`
hook is a guard and **fails closed**: exit 0 allows the call, exit 2 blocks it,
and anything else (another exit code, a command that can't start, a timeout)
blocks it too, logged as `hook.failed_blocked`. Each hook runs in its own process
group, which is killed on timeout:

```yaml
# ~/.agent/settings.yaml
hooks:
  before_tool:
    - match: "bash"
      command: "./guard.sh"
      timeout: 10            # seconds, at most 300 (default 30)
  after_tool:
    - match: "*"
      command: "./log-call.sh"
```

Set `on_failure: allow` on a hook in your global file to make it advisory; a
project's hooks always fail closed. If a guard rewrites a call, the rewritten
call is permission-checked again before it runs. A discovered target invoked
through `use_tool` receives the same target hooks, argument checks, memo and
side-effect accounting as a direct call. The resolved target remains available
through `use_tool` without being added to the direct tool list; `arguments: null`
is accepted as an empty arguments object. If a hook changes a parallel read into
a mutating tool, the batch runs sequentially.

Profile rule syntax (`tool_rules`, `path_rules`, `bash_rules`) is shown in
[Create your own agent](../use-cases/customize.md#create-your-own-agent).

### Conditional reminders

`reminders` in the global settings file accepts `rules`, `max_injections`
(default 8, range 1–64), and `strict` (default false). A project settings file
may supply only `rules`, enabled by the existing global boolean
`trust_project_hooks: true`. This is the same broad opt-in that enables project
shell hooks, not a new file-specific content grant. A project cannot trust
itself or set strictness/the shared run cap. Both `.agent/settings.yaml` and
legacy `.garuda/settings.yaml` are supported; rules from different files retain
separate source identities. `garuda config trust` binds `garuda.yaml`, which is
a separate format and does not authorize these settings-file reminders.

Each rule accepts only:

| Field | Contract |
|---|---|
| `id` | 1–64 ASCII letters, digits, `_`, `.` or `-`; unique in its source |
| `text` | 1–2048 characters of advisory text, never executed |
| `max_injections` | 1–8, default 1, per native run |
| `when.tool` | Case-sensitive tool-name glob, at most 256 characters |
| `when.event` | Only `tool_result` in this slice; requires this or `tool` |
| `when.outcome` | Optional `success` or `error`, from the completed result |
| `when.arguments` | With `tool` only: up to 8 top-level argument names, each mapping to exactly one `literal` string (at most 8192 characters) or `glob` string (at most 256); all must match |

Patterns compare full strings, not substrings. Glob syntax is `*`, `?`, and
character classes; regexes, callables, commands, unknown fields and a missing
tool/event selector are invalid. Matching sees the final resolved tool call and
post-hook result, including parallel calls and cached deliveries. Permission
denials, guard-blocked calls, and the separately owned completion gate do not
produce after-tool observations. Event-only rules can match result outcomes
without inspecting arguments or result text.

??? note "Limits, deduplication and audit records"
    At most 32 rules load across all sources, from unique-key YAML settings files
    of at most 1 MiB each. A tool rule matches only when its complete JSON arguments
    fit within 16,384 aggregate string characters, 256 tree nodes and depth 8;
    integers must fit 64 bits and floats must be finite. Over-limit arguments are
    skipped whole. Nothing matches a clipped prefix.

    Only one reminder per rule can wait in the queue. Already delivered identical
    tool-name/complete-arguments/outcome triggers are deduplicated for that rule;
    different triggers can repeat within its budget. Counters and deduplication
    survive compaction. Native phases sharing a run, including rigorous mode's
    planner and repair attempts, share the cap. A new native run gets a new budget,
    including on resume; historical messages do not authorize new rules. Event-only
    triggers with over-limit arguments rely on pending deduplication and caps.
    Pending notes at termination
    are not injected and cannot extend the run. External ACP harnesses do not use
    native steering and do not receive these reminders.

    Invalid rules warn with their source and index and are omitted while valid
    siblings continue. A malformed block/file is omitted. Set global
    `reminders.strict: true`, or call `build_hook_registry(..., strict_reminders=True)`
    in Python, to refuse loading on errors. Untrusted project rules are reported as
    `reminder.untrusted` and ignored. Duplicate ids in one source are refused.

    The event trail records only rule/run ids, source, action and cumulative counts,
    with at most 256 diagnostic events plus one final snapshot per loaded rule.
    Snapshots retain exact counts when diagnostic events are omitted (up to the
    signed 64-bit counter ceiling). The existing dashboard run JSON's
    `trajectory.reminders` exposes the latest snapshot, including whether it is
    final and how many diagnostic records were omitted. Absent historical records
    stay absent rather than reporting a known zero.

Reminder text is present only in delivered conversation notes, not in these
audit records. See the
[reminder demonstration](../use-cases/customize.md#remind-the-agent-after-relevant-tool-calls).
Read [Safety and workspaces](safety-and-workspaces.md) before enabling project
code, permissive modes, network access, or host-backed execution.

## Usage ledger

Garuda keeps a usage ledger in your Garuda home (`usage/YYYY-MM.jsonl`, owner-only, one
file per month) so statistics survive pruned sessions. It records **identities and counts
only**: ids, role, origin and call purpose as separate fields, harness, adapter version
and exact model id, token counts, a known cost or `null`, and durations. It never holds
task text, prompts, outputs, tool arguments, account names, raw provider payloads or
paths, and the writer refuses any field outside its schema.

- A native session's calls are written as they happen, once each, including the
  summarizer, `buffer_query`, contract and verifier calls that used to be uncounted; its
  ledger totals equal the session's own metrics.
- An external (ACP) harness's usage reports stay **snapshots** (latest wins, never summed
  and never a call count) until a policy for that exact adapter version is proved.
  Simultaneous per-turn and cumulative reports are never added together. A gap, reset,
  decrease or adapter change leaves the delta unavailable instead of guessing.
- An external run's usage is recorded after the harness closes, on every outcome, so a
  failed or cancelled turn keeps the cost its adapter reported. A run in a harness's
  confinement image is keyed by the adapter version the image itself reported and
  marked `confined: true`.
- Unknown cost stays unknown (`null`), never zero. A session killed mid-run is incomplete
  until reconciled from its event log, which adds only what is missing.
- Month files are kept for 13 months; cleaning up sessions does not touch them.

## Study traces

An external harness's run keeps a trail in its session (`acp-events.jsonl`). A long
run's trail is rotated by size: at 64 MiB the file moves to
`acp-events.000001.jsonl` (then `000002`, and so on) and a new one starts; the
newest 8 rotated files are kept beside the current one and older ones are
deleted. `sessions show`, `flow export`, the trajectory a run saves with
`--trajectory FILE` and the dashboard read every kept file in order; a trail that lost
its oldest files says `pruned`. By
default it holds metadata only: ids, tool kinds, statuses, lifecycle, prompt
digests and usage reports, never the harness's messages or tool calls. To study and
optimise a workflow, opt in to tool detail in your own settings (a project file
cannot set it):

```yaml
# ~/.agent/settings.yaml
observability:
  trace_detail: commands   # metadata (default) | commands
```

With `commands`, each persisted tool call and tool result also keeps its title,
command and up to five paths it names, the parent tool call when it ran inside a
harness subagent (Claude Code's `Task`), and the message of an error event. Each
field is redacted for secret patterns and bounded (300 characters, 500 for an
error message); a cut field says `truncated`, a scrubbed one `redacted`. Tool
output is never kept, not even a failed call's: a failed tool result keeps only
its `status: failed`. An unknown value keeps `metadata`.

Each ACP session records the level its trail was kept at as `trace_detail`
(`metadata` or `commands`), and `sessions show` (text and `--json`) and the flow
trajectory and export report it, so a study knows which detail it can rely on.
Sessions recorded before this was added report `null` (text: `unknown (not
recorded)`); so does a native session, which keeps no ACP trail. The level is
read when the run starts: changing the setting later does not relabel an
existing trail, and a resumed session records the level of its latest run.

Independently of the level, an ACP session records what the agent offered
(`acp_session`: its `initialize` identity, each session option with its current
value and choices, and its modes). These are the options as the agent offered
them at `session/new`, before the role's options are applied, so an option's
"current value" there is the agent's default, not necessarily what ran. The
options Garuda applied for the role are in `role.acp_options`, and the model the
agent reported running is `reported_model`. The session also records the code
and a redacted message of a run that failed (`error_code`, `error_detail`), and
`sessions show` adds `approval_summary` (see [Sessions](sessions-and-flows.md)).

## Runtime capacity

Limit how many runs of one runtime may be active at once, across every way of
starting one (CLI, SDK, dashboard, server, handoffs):

```yaml
# ~/.agent/settings.yaml
capacity:
  native: 2
  claude: 1
  codex: 1
```

- A foreground run that finds its runtime full is refused at once
  (`runtime 'native' is at its capacity of 1`).
- Background runs (`garuda run --bg`) wait in a durable first-in, first-out
  queue per user and runtime (`~/.agent/queue/`) and draw from the same limit;
  there is no separate queue capacity.
- A runtime with no entry isn't limited. Only the global settings file can set
  this. The same ceiling can be written as `harnesses.<id>.max_parallel` in
  your own `garuda.yaml`; when both are set they must agree
  (`config.conflict` otherwise), and a project file can change neither (a lower project `max_parallel` shows only in
  `garuda config show`). See [`harnesses`](../reference/configuration.md#harnesses) in the reference.
- A runtime alias shares its target's limit and queue.
- Background runs fix their effective `garuda.yaml` role before they queue. A
  role with a dynamic `fallback` chain is refused by `garuda run --bg` (run it
  in the foreground), and a worker refuses if the role's runtime or model
  changed while it waited. A Linux dashboard **Queue in background** start
  does accept fallback chains: it freezes every candidate at preview and records an
  owned probe's selection before prompting
  ([Web dashboard](web-dashboard.md)).
- A slot whose owner died stays counted until Garuda can prove its child
  processes are gone, so a crashed run can't be silently replaced. `garuda
  doctor` shows held slots and leases.

How the queue and capacity records are kept consistent (claims, fences,
migrations) is described for contributors in
[Architecture → conventions](../ARCHITECTURE.md#conventions).

## Agent definitions

Agents live in `~/.agent/agents/` (yours) and `.agent/agents/` (the
project's). A version 1 definition extends a packaged agent and changes only
what it needs:

```yaml
# ~/.agent/agents/careful-coder.yaml
version: 1
extends: garuda/build
instructions:
  text: |
    Make the smallest change that fixes the problem.
```

The format, every field, and the checks Garuda runs before an agent starts are
in the [Agent definitions guide](agents.md). A project agent can't raise its
permission mode above `agents.project_ceiling` (default `smart`):

```yaml
# ~/.agent/settings.yaml
agents:
  project_ceiling: smart   # readonly | smart | auto | yolo
```

## Roles and flows: garuda.yaml

`garuda.yaml` is an optional file that names **roles** — which harness and
exact model to use for which job — and the flows and checks built on them.
Nothing that works today needs it, and `settings.yaml` keeps working
unchanged beside it.

- The **user** file lives next to your settings, normally `~/.agent/garuda.yaml`.
- A **project** file `garuda.yaml` at the repository root may add checks and
  flows and narrow your roles.

This section explains the file; the [Configuration reference](../reference/configuration.md) lists every
key with its type, default, allowed values and how the two files combine.

`garuda init` proposes a user file (`--project`: a project file with checks
from marker files), `garuda config show` prints the effective configuration
and where each value came from, and `garuda config show --flow NAME` prints a
flow, packaged or yours, to copy. Three flows are packaged: `plan-only`,
`pair` and `plan-build-review`; they name the roles `scout`, `planner`,
`coder` and `reviewer`, which you define.

```yaml
# ~/.agent/garuda.yaml
version: 1
defaults: {role: coder}
harnesses:
  claude: {allowed_models: [<exact-id>], max_parallel: 2,
           confinement: {image: <your-image>}}   # Docker, for the no-edits roles
  codex: {allowed_models: [<exact-id>], handshake_timeout_sec: 90}
roles:
  planner:  {harness: claude, model_id: <exact-id>, permissions: smart, write_policy: no-edits}
  coder:    {harness: codex, model_id: <exact-id>, effort: high,
             fallback: [{harness: claude, model_id: <exact-id>}],
             consult: [planner]}   # not the reviewer: a role the coder consults can't review it
  reviewer: {harness: claude, model_id: <exact-id>, permissions: smart, write_policy: no-edits}
consults: {max_per_session: 5, timeout_sec: 600, max_answer_chars: 8000}
sessions: {keep_days: 30}
approvals: {park_timeout_sec: 1800}
```

How the layers combine (package default, then user, then project, then the
command line):

- A role or flow with the same name **replaces** the whole definition below it.
- Permission ceilings and consult limits **intersect**: the stricter one wins.
- Checks **accumulate**; an identical check is listed once.
- `harnesses`, `sessions.keep_days`, `fallback` chains, `consult` grants and a
  role's `approvals.allow` patterns are **yours only**: a project file may keep
  a subset or remove them, never add.
- `check_limits` may only be **lowered** by a project file
  (`config.project_widening` otherwise); see [Check time limits](#check-time-limits).
- `--runtime` or `--model` on the command line, or `--resume … --as`, skips
  an implicit `defaults.role`. An explicit `--role` with `--resume … --as` must
  name a role on the `--as` runtime (`config.conflict` otherwise).

The file is strict: unknown or duplicate keys, YAML tags, values out of range
and an `authority` key are refused with the full path of the value, before
anything starts. A `settings.yaml` key such as `routing` in a `garuda.yaml`, a
`max_parallel` of yours that disagrees with `capacity`, or a `--runtime` that
contradicts the selected role is refused as `config.conflict`. A `version`
other than `1` is `config.unsupported_version`.

### Keys and values

Every key, with its type, default, allowed values and how the user and project
files combine, is in the [Configuration reference](../reference/configuration.md):
[`defaults`](../reference/configuration.md#defaults),
[`harnesses`](../reference/configuration.md#harnesses),
[`roles`](../reference/configuration.md#roles),
[`flows`](../reference/configuration.md#flows),
[`checks`](../reference/configuration.md#checks),
[`check_limits`](../reference/configuration.md#check_limits),
[`consults`](../reference/configuration.md#consults),
[`sessions`](../reference/configuration.md#sessions) and
[`approvals`](../reference/configuration.md#approvals). The sections below
explain the keys that need more than a table row.

### Flow steps

A flow step has a `role` or a `parallel` list of roles, and may name
`inputs` and `outputs` (artifact types), `write_policy: no-edits`, a `review`
and `retries` (every step key: [`flows`](../reference/configuration.md#flows)). Every input must be an output of an earlier step;
after a parallel group, a step receives every member's artifact of that type.
An input is a type (`notes`: the latest earlier one) or a mapping that names
its producer, `{type: notes, from: scout-api}`. See
[What passes between steps](sessions-and-flows.md#what-passes-between-steps).
`retries` reruns a plain step that failed or gave no usable output and is
refused on a parallel group, a reviewed step (use `review.max_rounds`) and the
terminal reviewer of a reviewed flow. See
[Retries](sessions-and-flows.md#retries). Artifact types are `plan`, `patch`,
`review`, `findings`, `notes` and `summary`.

A flow's **review** is written on the reviewed step and done by the flow's
last step:

```yaml
flows:
  build-and-review:
    steps:
      - {id: build, role: coder, outputs: [patch], review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, inputs: [patch], outputs: [review]}
```

- `by` must be the role of the flow's last step, which must output `review`;
  a step cannot review itself.
- `max_rounds` (0 to 10, default 1) is how many times the reviewed step may
  run again with the findings, so `2` allows three rounds.
- `gate` (default `strict`) derives a finding's severity: an unmet
  requirement, or a finding that states a check fails or a requirement is not
  met, requests changes whatever its label. A nit that only mentions tests or
  the spec does not, and an `unverified` requirement does not block.
  `labels` trusts the labels.
- `independent` (default `true`) refuses a reviewer that runs as the same
  harness and model as the reviewed role, one of its fallbacks, or a role it
  may consult. `false` allows that.
- Everything the last step takes as input must exist when the reviewed step
  finishes. See [Reviews](sessions-and-flows.md#reviews).

A **parallel group** (`parallel: [a, b]`, up to 16 roles) runs its members at
the same time as read-only reviewers of one snapshot of the workspace; none of
them can edit it. A native member runs read-only; an external member must be a
`permissions: readonly` role, which runs in Docker confinement
(`flow.parallel_reviewer_not_readonly` otherwise). A later step that takes the
group's output type receives every member's artifact. A group cannot be
reviewed, retried or `long_run`, and a checked flow or a dashboard-owned flow
refuses it (`flow.parallel_verification_unavailable`).

```yaml
flows:
  audit:
    steps:
      - {id: build, role: coder, outputs: [patch]}
      - {id: audit, parallel: [security, tests], inputs: [patch], outputs: [findings]}
      - {id: fix, role: lead, inputs: [patch, findings], outputs: [summary]}
```

### Step limits

A step, or a flow as the default for all its steps, may set `limits` in whole
minutes, so a long step cannot hang the flow (ranges and defaults:
[`flows`](../reference/configuration.md#flows)):

```yaml
flows:
  long-build:
    limits: {silence_min: 30}            # every step: stop after 30 silent minutes
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        limits: {deadline_min: 720, tool_silence_min: 180}
```

`deadline_min` is the step's wall-clock budget; `silence_min` is how long an
external harness may send nothing while no tool call is running and no
approval is waiting, and `tool_silence_min` the same while a tool call is
running. A step's own keys override the flow's, key by key. The deadline applies to native and external steps; the silence limits
only to external ones. A step that runs out stops with `flow.step_deadline` or
`flow.step_silent`, and `garuda flow resume` runs it again; see
[Step limits](sessions-and-flows.md#step-limits). Without `limits` a step has
no deadline and no silence watchdog, as before.

### Long steps

An external (ACP) step, or a flow as the default for its ACP steps, may set
`long_run` to run over many turns in one step (whole numbers; `{}` takes every
default; ranges: [`flows`](../reference/configuration.md#flows)):

```yaml
      - id: build
        role: coder
        outputs: [summary]
        long_run: {max_hours: 10, session_turns: 15, session_hours: 3,
                   max_turns: 200, no_progress_turns: 3}
```

`max_hours` is the step's whole budget (and its deadline); `session_turns`
and `session_hours` decide when Garuda starts a fresh harness session;
`max_turns` caps the turns the step sends; and `no_progress_turns` is how many
turns without a measurable change pause the step. A step's own keys override the flow's, key by key. `long_run` on a parallel
group is refused when the flow loads, and on a step whose role is native when
the step starts (`flow.long_run_unsupported`); a flow's default skips native
steps. See [Long steps](sessions-and-flows.md#long-steps). Without `long_run`
a step sends one prompt, as before.

### Approval wait

`approvals.park_timeout_sec` is how long an approval asked by a background
run waits in the inbox (the dashboard's Approvals page or
`garuda approvals answer`) before the request times out and counts as a denial.
This covers background and dashboard flow steps, whose approvals are answered
outside the terminal. A step started from the dashboard in the foreground waits
on the dashboard's own 5-minute timeout instead. The default is 300 seconds,
and a project file may only lower it; range and layering are in
[`approvals`](../reference/configuration.md#approvals).

### Worktree isolation

A flow may set `isolation: worktree` so it runs in its own Git worktree from
your checkout's `HEAD` instead of in your checkout (`shared`, the default):

```yaml
flows:
  overnight:
    isolation: worktree        # or shared (the default); `auto` is not offered
    steps:
      - {id: build, role: coder}
```

`garuda flow run NAME --isolation worktree` (or `--isolation shared`)
overrides it for one run.
Your checkout, its index and `HEAD` stay as they are until you merge the flow's
work; each step attempt is checkpointed and can be rolled back. A flow without
the key keeps its definition digest. Dashboard flow starts refuse a flow that
sets `isolation: worktree` (`flow.isolation_unsupported`); run it with
`garuda flow run`. See
[Worktree flows and checkpoints](sessions-and-flows.md#worktree-flows-and-checkpoints).
A single run gets its own worktree with `garuda run --isolation worktree`
([Worktree sessions](sessions-and-flows.md#worktree-sessions)).

### Checks

`checks` lists acceptance commands that run after the work, each a string or
a mapping:

```yaml
checks:
  - "python -m pytest -q"
  - {run: [npm, test], cwd: web, env: {CI: "1"}}
```

- `run` is a shell string or an argument list; `cwd` is a path inside the
  repository; `env` maps names to strings. `mode` is `host` (the default) or
  `docker`: a `docker` check runs in a container from `image` (default
  `python:3.12-slim`, never pulled) with the workspace mounted read-only at
  `/workspace` and no network. Without Docker or the image, `garuda run`,
  `garuda flow run` and `garuda flow resume` refuse before any agent or step
  starts (so no quota is spent); if Docker goes away mid-run the check is
  refused, never passed. A check container left by a Garuda that was killed
  mid-check is removed by `garuda runtime recover --session <id>`.
- They run after `garuda run` sessions and after `garuda flow run`, beside any
  `--check COMMAND` you pass, and an identical check runs once. A flow with
  checks is a checked flow: it verifies on Linux only and refuses parallel
  groups and `retries`.
- A project file's checks run only after `garuda config trust`.

See [Verification](sessions-and-flows.md#verification) and
[`checks`](../reference/configuration.md#checks) in the reference.

### Check time limits

A check command may run for 900 seconds and a flow's whole check phase for
3,600 seconds. A test suite that needs longer can say so:

```yaml
# ~/.agent/garuda.yaml
check_limits: {timeout_sec: 7200, phase_timeout_sec: 21600}
```

`timeout_sec` bounds one check command, including each `--check CMD` of a
plain run; `phase_timeout_sec` bounds every check of a checked flow together.
Your user file may raise either value up to its maximum; a project file may
only lower it (`config.project_widening`). A check that runs out fails as timed out; a check
phase that runs out stops verification with `verification.phase_timeout`. The
limits are part of the flow's frozen check request, so `flow resume` runs the
original checks under the limits they started with. Which checks run, and the
trust a project's checks need, are unchanged. See
[`check_limits`](../reference/configuration.md#check_limits).

### Harness startup timeout

`harnesses.<id>.handshake_timeout_sec` is how long Garuda waits for an
external (ACP) harness to answer its startup calls (`initialize`,
`session/new`, `session/load` and setting role options), in whole seconds
from 5 to 600; the default is 30. Raise it when a harness starts slowly on a
loaded machine and runs fail with `initialize exceeded its 30s deadline`; the
error names the setting to raise. It applies to every run of that harness,
with or without a role, and only your user file may set it.

### Migrate from settings.yaml

`garuda config migrate` previews the user `garuda.yaml` that carries what
`settings.yaml` already says (trusted runtimes as `harnesses`, `capacity` as
`max_parallel`); `--write` applies it, keeping a backup of any existing file.
It never removes anything from `settings.yaml`, and running it twice changes
nothing.

### Trust a project file

A project file can narrow your roles without asking. It cannot make Garuda
run something it chose — its `checks`, or a model string for the `native`
harness — until you trust it: `garuda config trust` shows exactly what the
file would run and asks. Trust covers those exact bytes in that repository;
any change to the file needs trust again, and a symlinked `garuda.yaml` is
refused. Until then those values are ignored and the run says so
(`config.project_untrusted`). A role a project adds may not ask for more
than `agents.project_ceiling` allows, and a headless run can never create
trust.

Project model trust follows the canonical runtime identity. A project alias
for the native runtime needs the same model trust as `harness: native`, and
`garuda config trust` displays that model choice before asking for trust. If a
runtime reference changes from external to native during planning, the run
refuses the external-only model. Retry to resolve the current configuration.

Harness `allowed_models` restrictions apply to every fallback candidate before
discovery or selection. Runtime aliases must satisfy both their own configured
allowlist and the canonical runtime's allowlist. Invalid candidates refuse the
configuration even when an earlier candidate is available.

### Run as a role

`garuda run --role coder` (or `defaults.role`, unless you pass `--runtime`, `--model` or
`--resume … --as`) runs as that role; with `--resume … --as`, `--role` must name a role on
the `--as` runtime, else `config.conflict`. A native role sets the model, reasoning effort,
permission mode and profile exactly as the matching flags would; a
`--permission-mode` you pass and the role's ceiling combine to the stricter
of the two. Model ids are used exactly as written, never matched loosely.

For an ACP harness, Garuda sets the agent's own model and effort options
(`session/set_config_option`) before the first prompt, and only on an adapter
version where that was proven (Claude Code adapters 0.110.1 and 0.85.0, and
Codex adapters 2.9.0 and 2.1.1). Install Codex ACP 2.9.0 for models such as
`gpt-6.2-sol`, and Claude Code adapter 0.110.1 for Haiku 5.5 (`haiku`) with
effort levels and `auto`; on 0.85.0, `haiku` is Haiku 4.5.
The agent must offer the exact id in its session. Garuda refuses before the
prompt if the id is missing or changed, or if the adapter version is unproven.
Roles that omit all three options can use other adapter versions when the run
requires no mapped readonly mode. The session records the role, the ids set
and the adapter version.

An ACP role selected through `--role` or `defaults.role` requires
`--workspace-kind local` (the default). With another workspace kind, its
ACP harness is not used: a configured `fallback:` entry that is native may
run, and a role without one refuses with `role.workspace_unsupported` before
starting. A run that names an ACP harness with `--runtime` refuses another
workspace kind the same way, with the same code, rather than running on the host. For read-only ACP roles, configure
[Docker confinement](safety-and-workspaces.md#read-only-external-harnesses-run-in-docker)
in the user file.

### A role's harness mode

An external harness has its own permission modes. `harness_mode` picks one for
a role, and `garuda run --role NAME --harness-mode MODE` overrides it for one
run. Each mode needs a minimum Garuda `permissions` level. A no-edits step only
allows a mode that cannot write, and Garuda refuses anything above that before
launch (`role.mode_exceeds_permissions`).

| Needs | Claude Code (`claude`) | Codex (`codex`) |
|---|---|---|
| `readonly` (cannot write) | `default` (asks before every change), `plan` | `read-only` (asks before edits) |
| `smart` (edits the workspace, asks for anything else) | `acceptEdits` | `workspace-write` |
| `auto` (the agent's own judgement decides what to ask) | `auto` | `agent` (asks only for actions it judges unsafe) |
| `yolo` (approves everything) | `bypassPermissions` | `agent-full-access` |

A run in Claude Code's `plan` mode stays in plan mode. Claude ends planning by
asking to approve the plan ("Approve Plan", which would switch to an editing
mode). Garuda always answers "No, keep planning" and returns the plan as the
run's reply, so the run completes with the plan as its output. Claude Code
plans with Sonnet when the configured model is Haiku (its own "haiku plan
upgrade"), so a plan-mode run can report and cost a larger model than the
role's other runs.

A role that names no mode gets one from what its step may do:

| The step may | Claude Code | Codex |
|---|---|---|
| Not edit (`no-edits`, or `permissions: readonly`) | `default` | `read-only` |
| Edit with `permissions: smart` | `acceptEdits` | `workspace-write` |
| Edit with `permissions: auto` or `yolo` | `auto` | `agent` |

The ACP permission ceiling follows the strictest setting. `--mode readonly`,
`--permission-mode readonly`, `--no-edits`, role `permissions: readonly`, and
role `write_policy: no-edits` all require a proven Docker container. Set
`harnesses.<id>.confinement.image` in your user `garuda.yaml`, including for
direct `--runtime <id>` runs. Garuda refuses missing or unproven confinement
with `workspace.readonly_unenforced`.
[Read-only external harnesses run in Docker](safety-and-workspaces.md#read-only-external-harnesses-run-in-docker).

On Claude Code and Codex, only an explicit mode under `permissions: yolo` can
approve everything; on a harness whose modes Garuda cannot select or classify,
`permissions: yolo` accepts the agent's own mode.
Named modes and mapped readonly modes require a proven adapter version
(Claude Code adapters 0.110.1 and 0.85.0, and Codex adapters 2.9.0 and 2.1.1). Other default
modes apply on those proven versions. A run with no role, including an SDK
run, may do at most what `permissions: smart` allows.

Every ACP run, on every harness, has a required authority: the level of the
mode Garuda selects for it (above), or the run's own `permissions` where Garuda
selects none. Before the first prompt, the mode the agent reports must need no
more than that, whether Garuda set it or not. Otherwise the run refuses with
`role.mode_unenforced`. That covers an agent that reports no mode, a mode
Garuda does not know, a harness whose modes Garuda does not classify, and an
unproven adapter whose own default is broader.
Claude Code adapter 0.110.1, for example, starts in `auto`. It is proven, so
Garuda sets `acceptEdits` for a `smart` run there; on an unproven version with
that default, a `smart` run refuses. A `permissions: auto` role still runs on an
unproven adapter that reports `auto`.

Garuda classifies these modes on harnesses where it cannot select one:

| Harness | Mode | Needs |
|---|---|---|
| OpenCode (`opencode`, from 2.3.2's handshake) | `build` (the default: runs tools by your OpenCode permission rules, which by default ask for nothing in or outside the workspace except `.env` reads) | `auto` |
| OpenCode | `plan` (no edits outside OpenCode's plan folder, but shell commands follow the same rules, so it can still write) | `auto` |

So an OpenCode run needs `permissions: auto` or `yolo`; a `smart` run, including
a plain `garuda run --runtime opencode`, refuses. Cursor, Goose, oh-my-pi (`omp`),
Pi, and any `runtimes:` entry with its own `runtime_id` (for example a renamed
Claude Code adapter) are not classified: Garuda does not know what their modes
allow, and the name an agent reports at `initialize` is its own claim, not
proof of what it is. Those run only under `permissions: yolo`, the top of the
scale: no mode can do more than the run explicitly allows, so there the agent's
own mode is accepted and recorded with `authority: null`. `auto` is not enough,
because an unclassified mode may approve everything. To keep a different
Claude Code or Codex adapter binary under the shipped tables, replace the
shipped manifest of the same id in trusted global settings rather than adding
a new id. For any other adapter, the trusted `runtimes:` entry that authorizes
its command may classify its modes itself; Garuda's own tables always win for
the harnesses above, and the session records `classified_by: runtimes`:

```yaml
runtimes:
  - runtime_id: my-agent
    kind: acp
    command: [my-agent-acp]
    modes: {ask: readonly, edit: smart, auto: auto, full: yolo}
```
 A readonly run, always in its Docker confinement, accepts any mode on
a harness that has no readonly mode (OpenCode, or an unclassified one): the
read-only mount is what stops writes, and the session records
`enforced_by: confinement`.

The session records the mode in `acp_mode` (and in the role's
`effective_mode`): the mode, its authority, the `required` authority, and
`source: garuda` when Garuda set it or `source: agent` when it is the agent's own.

Options depend on the role's model, so Garuda sets the model first and checks
effort and mode against what the agent then offers. A model the agent does not
offer refuses with `role.model_unavailable` and lists the models it does offer.
A mode the model cannot use refuses with `role.option_not_applied`, naming the
model and the permissions that fit. For example, Claude Code 0.85.0 runs
`haiku` in `acceptEdits` when `auto` is requested, so use `permissions: smart`
with that model, or adapter 0.110.1.

To find these before a run, `garuda config check` checks every role and
`fallback` entry. Without options it runs nothing: it checks that each model,
effort and mode is settable on some proven adapter version. With `--probe` it
launches each external harness once per entry, without a prompt, in an empty
scratch folder. It then sets the model, effort and mode as a launch would and
reports what the installed adapter refuses. It exits `1` on any error.

```bash
garuda config check --probe
```

```text
[ok] coder: claude haiku — claude 0.85.0 offers mode=acceptEdits, model=haiku
[error] fast-coder: claude haiku — claude 0.85.0: role.option_missing: the agent offers no 'effort' option for model 'haiku' this session
```

A read-only ACP role is not probed, because it runs in its Docker image's
adapter. A harness that does not answer is reported as `not-checked`.
For harnesses without a mapped readonly mode, the Docker mount enforces the
workspace write restriction. The session records the selected mode with the
model and effort. Codex quota-bound recovery and consult forwarding have
separate proofs, both limited to 2.1.1.

```yaml
roles:
  claude-coder: {harness: claude, model_id: sonnet, permissions: smart}          # acceptEdits
  careful-coder: {harness: claude, model_id: sonnet, harness_mode: default}      # asks for each edit
  codex-sandboxed: {harness: codex, model_id: MODEL_ID, harness_mode: workspace-write}
```

A foreground flow or headless run answers no approval requests, so whatever a
mode asks about is denied: every edit in `default` or `read-only`, and in Codex
`workspace-write` a command that needs more than the sandbox, such as a test
run. A Codex coder that must run commands in a flow needs `permissions: auto`
(Codex `agent`). Codex
ends its turn when it is refused a command it needs, which fails the step with
the denied action named. Use an asking mode when you answer approvals yourself:
`garuda run --role NAME` in an interactive terminal asks you about each request.

### Commands a flow step may run without you

A role may name the shell commands its harness may run in an unattended flow
step, so a coder can run its own tests:

```yaml
# ~/.agent/garuda.yaml
roles:
  coder:
    harness: claude
    model_id: <exact-id>
    approvals:
      allow:
        - "python -m pytest*"
        - "npm test"
        - "npm run lint*"
```

When the step's harness asks to run a command (`session/request_permission`),
Garuda allows it without a person only if all of these hold. Anything else
takes the usual path, which in a foreground flow is a denial and in a
background flow a parked approval:

- The request is a shell command: ACP tool kind `execute`, with the command
  in the request's `rawInput.command` (claude-agent-acp and codex-acp send
  it). Edits, deletes, moves, fetches, reads and every other kind are never
  allowed this way. Neither is a command whose working directory is outside
  the step's workspace.
- The command holds none of `;` `&` `|` `` ` `` `$` `>` `<` `\` or a line
  break, so `python -m pytest; rm -rf ~`, `python -m pytest | tee log` and
  `python -m pytest $(...)` are denied even though they start with an allowed
  command.
- The whole command, trimmed and with runs of whitespace collapsed to one
  space, matches one pattern with shell-glob rules: `*` is any text
  (spaces and `/` included), `?` one character, `[...]` a set. `npm test`
  allows exactly `npm test`, not `npm test --watch`; `python -m pytest*`
  allows `python -m pytest`, `python -m pytest -q tests/` and also
  `python -m pytestfoo`.

The patterns are strict: `allow` is a list of at most 32 non-empty strings of
at most 200 characters, without duplicates. A pattern that holds one of the
characters above (it could never match), or whose first word is not a literal
program name (`*`, `py* -m pytest`), is refused with its full path, for
example `roles.coder.approvals.allow[1]`. `allow: []` allows nothing.

Only flow steps that may edit use the list, in the foreground and in the
background. A no-edits step, a role with `write_policy: no-edits` or
`permissions: readonly` (which run in Docker confinement) and parallel
review groups never do. `garuda run --role NAME` does not use it either: an
attended run asks you, and a headless one denies, as before. Neither does the
SDK.

A project file may only narrow your list: it may repeat a role with a subset
of your patterns, or `allow: []`, and a project role that leaves `approvals`
out keeps yours. A pattern you did not list, or an allow-list on a role you
did not define, is refused as `config.project_widening`. A role without
`approvals` behaves exactly as before, and its identity digest is unchanged;
adding the key changes the role's digest, and the role on each step session
lists the patterns (`role.approvals_allow`).

Each command allowed this way is recorded on the step session like any other
approval decision: an `approval:<id>` record with `outcome: allow`,
`decided_by: allow_list`, the `pattern` that matched and the normalized
`command`. `approval_summary` counts it as allowed and adds `allow_listed`,
and a long step's progress does not list it as denied. See
[What the allow-list allows](safety-and-workspaces.md#what-a-roles-allow-list-allows).

### A role's agent

`roles.<name>.agent: careful-coder` runs the role under an [agent definition](agents.md)
(`profile:` is the older spelling of the same key; naming two different agents is
`config.conflict`). The definition is resolved for the harness that will actually run, after any
fallback was chosen, and its digest becomes part of the role's identity on the session, so
changing the definition changes the identity.

For an ACP role, `garuda run --agent NAME` and `garuda run --agent-file PATH`
use the same projection as the role's `agent:` setting. This applies to roles
selected with `--role` or `defaults.role`, including background runs. If the role
and command line select different definitions, the run refuses with
`config.conflict`. A queued run requires the selected definition to match the
digest recorded at admission. The implicit `build` default only applies to
native runs.

- **Native roles** run exactly as `garuda run --agent careful-coder` would. If the role and the
  definition name different efforts, the run refuses (`config.conflict`).
- **ACP roles** (an external harness has its own prompt, skills and memory) receive only what
  the harness can honour: the definition's `model.effort`, its `permissions.mode` (combined with
  the role's as the stricter of the two) and its appended `instructions`, which arrive as a
  labelled block of user-supplied role instructions before your first task message, never as a
  system prompt. Anything else the definition asks for, directly or through `extends` - skills,
  memory, a tool list, `tools.mcp`, limits, completion checks, a final-output schema still in
  effect (one dropped with `output: {schema: null}` is fine), permission
  rules, a model binding, or replacing the prompt - refuses by name as
  `agent.field_unsupported`; defaults a definition does not declare are not expanded and
  rejected. An explicit `permissions.mode` requires a proven harness mode or read-only
  confinement. Forwarding MCP servers to an external harness is not enabled. A fallback that changes
  the harness kind is projected again, and a definition the new harness cannot honour refuses
  rather than falling back.
- **Consulted native roles** keep the definition's model, instructions, memory and skills but use
  the consult profile's read-only tools and limits, whatever tools the definition grants. A
  definition that requires a final-output schema or a completion check cannot be honoured by a
  read-only question-and-answer child and refuses the consult
  (`consult.target_unavailable`).

### Fallbacks

A role's `fallback` list (your user file only; a project file may only remove
entries) is tried once, before the run starts. Garuda moves past the role's
own harness, or an entry, only when its CLI is not installed
(`harness.cli_missing`), its documented login check says you are logged
out (`harness.logged_out`), its quota is proved exhausted
(`harness.limit_reached`), or it no longer offers the entry's model
(`role.model_unavailable`). For the model check, Garuda starts the adapter
once without a prompt and reads the models a new session offers. This happens
only for an entry that names a model and has another entry after it, and only
a proven adapter version's answer counts. A login check or model probe that fails, times out
or answers something unexpected is not a reason to move on. An effort or mode
that the model does not offer refuses rather than falls back. Once a prompt is sent there
is no fallback, and trust, configuration or confinement errors refuse rather
than fall back. The session records which harness was planned, which one ran
and why; if none can start, the run refuses and lists every reason.

When the role's harness is logged out and no `fallback:` entry can be taken,
the run refuses before anything starts with
`harness.logged_out: role <role> runs on <harness>, which is not logged in.`
followed by the harness's login hint (exit 2); a role with no `fallback:` list
does the same.

If the selected ACP harness fails during startup, the role run reports
`role.start_failed` with the startup error. The role's configured
pre-start chain is its only fallback.

## Environment variables

| Variable | Purpose |
|---|---|
| `GARUDA_REASONING_MODEL` | Reasoning model; beats `GARUDA_MODEL` |
| `GARUDA_MODEL` | Default model selection (reasoning role) |
| `GARUDA_COLLECTION_MODEL` | Collection model, used only when collection is enabled |
| `GARUDA_GLOBAL_SETTINGS` | Global settings path |
| `GARUDA_SESSIONS_DIR` | Session-store location |
| `GARUDA_MCP_MERGE` | Disable project/global MCP merge with `0` |
| `GARUDA_MCP_MAX_DIRECT_TOOLS` | Direct MCP schema threshold |
| `GARUDA_MODEL_MAX_CONCURRENCY` | Per-provider model-call cap |
| `GARUDA_TOKEN_PRICES` | Reproducible price overrides |
| `GARUDA_SERVE_TOKEN` | JSON-RPC server bearer token |
| `GARUDA_TRACING` | Enable OTLP tracing |

## Next steps

- [Configuration reference](../reference/configuration.md): every
  `garuda.yaml` key with its type, default and range.
- [External harnesses](external-harnesses.md): install and log in to Claude
  Code, Codex, OpenCode and others.
- [Your first flow](first-flow.md): put roles and a flow to work.
- [Safety and workspaces](safety-and-workspaces.md): what permissions,
  confinement and project trust protect.
