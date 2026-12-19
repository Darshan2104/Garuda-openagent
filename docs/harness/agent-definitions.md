# Agent definitions

Write one file that says how an agent behaves (its instructions, tools, permissions, limits and model) and run it by name with `--agent`.

An agent definition is one YAML (or `agent.md`) file that bundles the
harness settings the other pages in this section describe one by one: the
[model](models.md), [instructions](project-instructions.md),
[tools](tools.md), [permissions](permissions.md), [skills](skills.md),
[memory notes](memory.md), [context](context.md) and
[limits](budgets-and-checks.md) of one agent. Write one when the packaged
`build`, `plan` or `explore` agents ([Modes](modes.md#the-packaged-agents))
don't fit a job.

An **agent definition** says how one Garuda agent behaves; the native runtime
runs it as a **profile**, selected with `--agent`. This page explains the
format and every field, for anyone writing or reviewing their own agents. For
step-by-step recipes, see
[Level 3 · Teach it your project](../use-cases/customize.md#create-your-own-agent).

!!! abstract "In short"
    - Write `version: 1` and `extends:` a packaged agent; change only what you
      need.
    - `garuda agent check NAME` validates it; `garuda agent show NAME` shows
      every effective value and where it came from.
    - Every entry point (CLI, chat, dashboard, `garuda serve`, Python) resolves
      a name the same way.
    - Most fields shape Garuda's native runtime, which needs a provider API
      key or a local model. On an external harness (Claude Code, Codex, ...) an agent can only
      set effort, permission mode and added instructions
      ([below](#agents-on-roles-and-external-harnesses)).

## Before you start

- Garuda installed, and a model the native harness can call
  ([Before you start](index.md#before-you-start)).
- A place for the file: `~/.agent/agents/` for an agent of your own in every
  project, or `.agent/agents/` inside one project.

## The smallest useful definition

<div class="gd-steps" markdown>

1.  **Write the file**

    ```yaml title="~/.agent/agents/careful-coder.yaml"
    version: 1
    extends: garuda/build
    instructions:
      text: |
        Make the smallest change that fixes the problem.
    ```

    The same file works in `.agent/agents/` in a project.
    `garuda agent new NAME --from garuda/build` writes this skeleton for you
    (add `--project` to write it into the project instead of your user
    directory):

    ```bash
    garuda agent new careful-coder --from garuda/build
    ```

2.  **Check it**

    ```bash
    garuda agent check careful-coder
    ```

    ```text title="What you should see"
    · agent.ok: user/careful-coder resolves (garuda/build -> user/careful-coder)
        fix: Nothing to do.
    ```

3.  **Run it**

    ```bash
    garuda run --agent careful-coder -t "Fix the failing test in tests/test_parser.py"
    ```

    `garuda run --agent careful-coder` uses everything from the packaged
    `build` agent, plus these instructions after its own.

</div>

Fuller definitions are under [Examples](#examples).

## Where agents come from

```mermaid
flowchart LR
  p[".agent/agents/<br/>.garuda/agents/<br/>(project)"] -- "not found there" --> u["~/.agent/agents/<br/>(you)"] -- "not found there" --> k["packaged<br/>build, plan, explore, investigate,<br/>reviewer, consult, harbor"]
```

- A bare name is looked up in that order; the first match wins, and
  `garuda agent list` notes the ones it shadows.
- `garuda/<name>` always means the packaged agent; `user/<name>` and
  `project/<name>` pick a location explicitly.
- `--agent-file PATH` runs a definition file directly. A file is a source,
  not trust: one whose real path is inside the workspace is still project
  content, held to `agents.project_ceiling` and unable to turn off a required
  completion gate (`agent.required_gate`), even though you typed its path. A
  repository can tell you to pass one of its own files, so where the file
  lives decides, not how it was named. To run such a file as your own, copy it
  to `~/.agent/agents/` or anywhere outside the workspace. `garuda agent check
  PATH` and `garuda agent migrate PATH` judge a file the same way.
- `--agents-dir DIR` reads agents from `DIR` instead of the project's
  `.agent/agents` and `.garuda/agents` for one run.

!!! warning "A project agent can replace a packaged one by name"
    A bare name is looked up in the project first. In a repository you did not
    write, run `garuda agent list` to see what it shadows, or name the
    packaged agent in full, such as `--agent garuda/build`.

## extends and how settings merge

- `extends` chains up to four levels.
- Settings merge key by key; lists replace.
- `instructions.text` is appended after the parent's; `instructions.mode:
  replace` drops the parent's text.
- `tools: {add: [...], remove: [...]}` edits the parent's tool list;
  `preset:` starts from a fixed set instead.
- A definition that extends itself is refused. To change a packaged agent,
  extend `garuda/<name>` under the same name.

## Fields

Every field is optional except `version: 1`. `garuda agent show NAME` prints
the effective value of each.

| Group | Field | What it does |
|---|---|---|
| Identity | `name`, `description`, `extends` | Name, one-line summary, parent agent |
| Model | `model.binding` | A named model binding from `settings.yaml` |
| | `model.effort` | `minimal`, `low`, `medium` or `high` reasoning effort |
| | `model.thinking_budget_tokens`, `model.max_output_tokens` | Thinking and output budgets |
| | `model.collection` | Settings for the optional collection model |
| Instructions | `instructions.text`, `instructions.files` | Text, or files relative to the definition |
| | `instructions.mode` | `append` (default) or `replace` |
| Memory | `memory.user` | Load `~/.agent/AGENTS.md` (default on) |
| | `memory.project`, `memory.project_mode` | Project memory files (default `[AGENTS.md, GARUDA.md]`; `[]` disables them), `first` or `all` |
| | `memory.max_chars`, `memory.max_total_chars` | Per-file cap (8,000) and whole-prompt cap (32,000) |
| | `memory.context_pack` | Add the `.context/` architecture, decisions, discoveries and conventions |
| | `memory.notes` | `"off"` (the default; quote it, since bare `off` is YAML false) or `propose`, which gives the agent a `remember` tool ([below](#memory-notes)) |
| Skills | `skills.from`, `skills.include`, `skills.exclude`, `skills.dirs` | Which skills the agent sees |
| | `skills.load` | `index` (names only, read on demand) or `full` |
| Tools | `tools.preset` | `all`, `read-only`, `none`, or `inherit` from the parent |
| | `tools.add`, `tools.remove` | Edit the list |
| | `tools.options` | Per-tool settings ([below](#tools)) |
| | `tools.subagents` | Agents `invoke_subagent` may start |
| | `tools.subagent_only` | Labels the agent as a subagent, as the packaged `reviewer` is; it changes no behaviour |
| | `advisor.role`, `advisor.max_notes`, `advisor.checkpoints` | A granted consult target, per-run note cap (default 2), and selected checkpoints: `repeated-failure` (default), `plan-ready`, `candidate-ready`; an empty list disables checkpoints. Notes require evidence citations; advice never verifies work |
| | `tools.mcp`, `tools.mcp_config` | Which MCP servers start, and from which config |
| | `tools.tmux`, `tools.marker_polling` | Terminal tool behaviour |
| Permissions | `permissions.mode` | `readonly`, `smart`, `auto` or `yolo` |
| | `permissions.rules.tools`, `.paths`, `.bash` | Allow, ask and deny rules |
| Context | `context.max_tokens`, `context.summarize_when_free_below_tokens`, `context.reserved_output_tokens`, `context.safety_margin_tokens` | The context budget ([below](#context-budget)) |
| | `context.max_tool_output_bytes`, `context.min_tool_output_bytes` | Tool output size (defaults 16384 and 2048 bytes; larger output is spilled to the session buffer) |
| | `context.condenser` | `microcompact`, `recent_window` or `summarizing` |
| | `context.request_preflight`, `context.adaptive_output`, `context.working_state_card`, `context.three_step_summary` | Context management switches |
| Limits | `limits.max_turns`, `limits.deadline_sec` | Turn and wall-clock budgets |
| | `limits.repeat_failure_steer_after`, `limits.repeat_failure_block_after`, `limits.repeat_failure_stop_after` | [Repeated-failure guard](../use-cases/change-code.md#stop-a-run-repeating-the-same-failing-call): steer after 3 identical failures (default), refuse the call once it has failed identically 4 times, wind the run down after 5 refused attempts. `0` turns a step off |
| | `limits.no_tool_stop_after` | Wind the run down after this many responses in a row that call no tool (default 5; `0` never). A specific note replaces the plain reminder from the 3rd. Applies only where a tool-free response does not already end the run (in a chat, a reply with text ends the turn) |
| Completion | `completion.mode`, `completion.verifier`, `completion.acceptance_contract` | When work counts as done |
| Workspace | `workspace.kind`, `workspace.docker.image`, `.network`, `.memory`, `.cpus` | Where commands run. `.memory` (a size such as `512m` or `2g`) and `.cpus` only narrow the limits you grant; an empty or `0` memory size, which Docker would read as no limit, is refused with `agent.invalid_value` |
| Output | `output.schema` | A JSON Schema the final result must match ([below](#structured-output)) |

### Context budget

- `context.max_tokens` is the context window. Leave it unset and the window
  comes from the model's own metadata (litellm's `max_input_tokens`), capped
  at 200,000 tokens (a smaller window is used as is, never raised), or 128,000
  when the model is unknown. A value you
  set always wins and is not clamped. Above 200k a long run carries every
  token on every call, and compaction only starts paying for itself past
  about 150k, so going higher is your choice to make explicitly. Each `budget`
  event records the window and where it came from (`context_window_source`:
  `config`, `model` or `default`).
- With a derived window, the output reserve is capped so at least half the
  window stays for the prompt: the 16k default would otherwise take half of a
  32k local model. The output requested from the model is capped the same way:
  `model.max_output_tokens: 20000` on a 32k model requests 14,384 tokens (half
  the window less the 2,000 safety margin), and a warning says so once.
- `context.summarize_when_free_below_tokens` summarizes once **free** prompt
  tokens fall below the value. `context.summarize_after_tokens` is the older
  name for the same setting and still works; it does not mean "after this
  many tokens". Set one of them, not both. Unset, the threshold is 7% of the
  prompt capacity (at least 2,000 tokens): about 7.7k free on a 128k window,
  12.7k on 200k, and 2k on 32k. A value you set is checked against the real
  window at run time and clamped to half the prompt capacity, with a warning:
  `8000` on a 16k model would otherwise equal the whole 8k capacity and
  summarize on every turn.
- On a small window the fixed prompt can fill most of the capacity on its own
  (the `build` agent's system prompt and tool schemas are about 6.6k tokens),
  so usage sits past the 92% critical mark that normally lets `microcompact`
  summarize again right away. After its first summary it then summarizes again
  only when about 2,000 tokens of history (or a twentieth of the capacity) lie
  outside the system prompt, the task and the recent turns, or after the usual
  growth of eight messages; `summarizing` skips a summary that would drop no
  history. A warning says once when the fixed prompt passes 75% of the
  capacity.
- Old tool output is pruned at 75% of the prompt capacity, before any
  summary. Both thresholds are fractions of the window, so they scale with it.
  Summarizing is a late guard on purpose: cache reads make a long context cheap
  to carry, and a summary rebuild rewrites the whole cached history.

| Window | Prompt capacity | Prune at | Summarize when free below |
|---|---|---|---|
| 32k (derived) | 16k | 12k | 2k |
| 128k | 110k | 82.5k | 7.7k |
| 200k | 182k | 136.5k | 12.7k |

Recognised but not supported yet: `write_policy` (set it on a
[role](../workflows/roles.md) instead) and `hooks.*`
(use [settings hooks](hooks.md)). They are
refused with `agent.unsupported_field` rather than ignored.

## Tools

```yaml
tools:
  preset: read-only           # all | read-only | none | inherit
  add: [bash]
  remove: [web_fetch]
  options:
    bash: {timeout_sec: 120, max_output_bytes: 65536}
    web_fetch: {allowed_domains: [docs.python.org]}
  subagents: [explore]
```

- `read-only` is the built-in tools whose declared effect only reads, plus
  `task_complete`. `remove` also drops a same-named tool an SDK caller supplied.
- `bash` options cap a command's run time and returned output.
  `web_fetch` and `web_search` take `allowed_domains` (a host and its
  subdomains, redirects included). That is a guardrail on what the tool
  requests, not network confinement.
- `edit` and `multi_edit` take `contract: legacy | versioned` (default
  `legacy`). See [Refuse edits to files that changed since they were read](../use-cases/change-code.md#refuse-edits-to-files-that-changed-since-they-were-read).
  Any other value refuses the definition.
- **Delegation is bounded.** `tools.subagents` (default `explore`, `plan`,
  `reviewer`) is enforced when a child starts and can only narrow further down.
  A run's whole tree is limited to two levels deep, eight launches, one child
  at a time, and never past the parent's remaining turns or deadline.
- A child with `output.schema` returns its accepted value to the parent through
  the ordinary `invoke_subagent` result. The tool metadata names the schema,
  producer session/profile and delivery state; the tool message contains the
  same value so the parent model can consume it. Producer identity uses the
  resolved profile name, including when selected as `project/NAME` or `user/NAME`.
  Up to 8 KiB is inline (less
  when the context budget is tight). Larger values use the parent's output
  buffer only when `buffer_slice` is admitted; otherwise delivery is explicitly
  unavailable. Receipt-aware character retrieval passes the complete reference
  as `child_result_reference`; legacy buffer-id-only reads remain available but
  do not establish typed-result integrity. Delegation does not add a retrieval
  tool or widen permissions.
- The complete rendered handoff, including schema, producer, delivery and
  workspace identity, stays inside the live tool-output byte budget. The typed
  envelope is capped at 64 KiB. Optional summary and workspace path detail can
  be explicitly omitted; the accepted JSON value and authoritative identities
  are never clipped and described as complete.
- Only the MCP servers you name in `tools.mcp` start.
- `browser` uses your real, signed-in browser through a local bridge. It exists
  only when the global settings file has a `browser` entry **and** the agent's
  tools name it (`add: [browser]`); `preset: all` does not include it. Its
  `action` argument picks a read action (`navigate`, `read_page`, `snapshot`,
  `find`, `wait`, `screenshot`, `list_tabs`, `scroll`) or an act action
  (`click`, `fill`, `send_keys`, `evaluate`, `upload`, `cdp`, `network`).
  Permissions treat them differently; see
  [the browser tool](browser.md)
  and [the `browser` setting](../reference/configuration.md#browser-in-settingsyaml).
  A browsing agent needs no `bash`:

  ```yaml
  version: 1
  tools:
    preset: none
    add: [browser, read_file, write_file, task_complete]
  permissions:
    rules:
      tools: {"browser:click": allow}   # optional: click without asking
  ```

## What goes into the prompt

The system prompt is assembled in this order, each part labelled:

1. the agent's own instructions (never cut; if they don't fit, the agent is
   refused);
2. `~/.agent/AGENTS.md` (`memory.user`);
3. the skills index;
4. project memory files, then accepted notes from `.agent/memory.md`;
5. with `memory.context_pack: true`, the `.context/` files.

Each file is cut at `max_chars` with a `memory.truncated` notice. When the
whole prompt is too big, the context pack is trimmed first, then project
memory. `garuda agent prompt NAME` prints the result section by section, with
sizes, estimated tokens and a digest.

## Structured output

```yaml
output:
  schema: schemas/result.json     # relative to this definition
```

- The agent must finish with a `result` that matches the schema (JSON Schema
  Draft 2020-12). A wrong shape gets up to two repair turns from the run's own
  budget; then the run fails with `agent.output_invalid` and returns no
  output.
- Validation establishes the JSON shape. The normal completion and verification
  gates still decide whether that value is accepted. A value with a valid shape
  that fails verification is withheld, as are invalid repair attempts.
- The schema is checked when the definition loads: at most 64 KiB, 32 levels
  deep and 64 references, with `$ref` only inside the same file. `format`,
  `pattern`, `patternProperties`, `content*`, `$id`, `$anchor` and `$dynamic*`
  are refused rather than ignored. Local `$ref` targets must be schema nodes
  (for example under `$defs` or `properties`); references into annotation or
  instance data such as `default`, `examples`, `const` and `enum` are refused
  before activation.
- The accepted value is `AgentResult.output` in Python. A child agent inherits
  the schema; `schema: null` drops it. Native runs only: a role on an external
  harness refuses an agent with a schema in effect, and accepts one that drops
  it with `schema: null`.
- A valid shape is not verification; acceptance checks still apply.

## Memory notes

`memory: {notes: propose}` gives the agent a `remember(text, scope)` tool,
where `scope` is `user` or `project`.

- It records a **proposal** (at most 500 characters, ten per task, shared with
  subagents) and changes no file. Secret-shaped text is refused and scrubbed
  from logs.
- `garuda memory list` shows proposals; `garuda memory review` lets you
  accept, edit or reject each one, at a terminal only.
- Accepted user notes go to `~/.agent/memory.md`, project notes to
  `.agent/memory.md`. They load as reviewed information, never as instructions.
- Acceptance is recorded so it can't be applied twice, and refuses symlinks,
  another project's proposals, and a proposal that changed after you saw it.

## Checks before a run

Version 1 is strict, so a mistake is caught before anything runs:

| Code | Means |
|---|---|
| `agent.unsupported_version` | A `version` other than `1` (a file without `version` is a [legacy profile](#older-profiles)) |
| `agent.unknown_field` | A field that doesn't exist (often a typo) |
| `agent.unsupported_field` | A recognised field that isn't supported yet |
| `agent.invalid_value`, `agent.unknown_tool_option` | A bad value or tool option |
| `agent.invalid_budget` | Output reserve plus safety margin don't fit `context.max_tokens`, or a deadline isn't positive |
| `agent.required_gate` | A project agent, or a legacy project profile, tried to turn off `completion.verifier` (`enable_verifier`), or the acceptance contract in `eval` or `rigorous` mode. A file inside the workspace passed by path (`--agent-file`) counts as a project agent |
| `agent.project_widening` | A project agent asked for more than `agents.project_ceiling` allows |
| `agent.output_schema_invalid`, `_unsupported`, `_ref`, `_too_large` | A problem with the output schema |

`garuda agent check NAME_OR_PATH` prints every diagnostic with its code, the
field path and a fix, and exits `1` on an error. A qualified name such as
`garuda/build` or `user/mine` is checked as that agent; any other target with a
`/` is a file path. A missing agent or file is `agent.not_found`. A project agent's Docker
limits can only narrow what you granted.

## One definition everywhere

`garuda run`, `garuda chat`, `garuda serve`, the dashboard and the SDK resolve
a definition through the same code, so `garuda agent show NAME --json` and the
prompt digest match whichever one runs it.

```python
from garuda import AgentSpec, SoftwareAgent

spec = AgentSpec.load("careful-coder", workspace=".")
agent = SoftwareAgent(workspace=".", agent=spec.narrow(limits={"max_turns": 40}))
```

- `SoftwareAgent(agent=...)` also takes a name, or a mapping
  (`AgentSpec.from_dict`; an inline mapping can't reference files). A spec is
  frozen, so concurrent runs never share one.
- `AgentSpec.narrow(...)` returns a stricter copy. Anything looser (a looser
  permission mode, more tools, wider MCP, subagent or domain allowances, larger
  budgets, a disabled check) is refused with `agent.narrow_refused`.
- `garuda serve` and the dashboard accept an agent **name** only. An inline
  definition or file over HTTP is refused (`agent.inline_over_http`);
  `--allow-agent` limits the names, and `--permission-ceiling` (serve) or
  `--max-permission` (dashboard) caps their permissions. On a serve started
  with `--allow-agent` or `--permission-ceiling`, a request that overrides the
  operator's launch settings (workspace, workspace kind, Docker host/image,
  agents dir, MCP config) is refused with `serve.launch_override_refused`; see
  [Call Garuda over HTTP](../use-cases/automate.md#call-garuda-over-http).
- Each run records the digest of the definition it started from. Resuming
  with a changed definition records both digests and leaves the earlier
  session as it was.

## Examples

### A reviewer that cannot edit

Use this when you want a second opinion on code and need to be sure the agent
changes nothing. The `read-only` preset gives it reading and search tools and
no shell, and `readonly` permissions deny every write tool.

```yaml title="~/.agent/agents/code-reviewer.yaml"
version: 1
description: Reviews code and reports problems; cannot edit
instructions:
  text: |
    You are a code reviewer. Read the code the task names and list each
    problem with its file and line, most serious first.
    Do not rewrite code that works. Finish with task_complete.
tools:
  preset: read-only
permissions:
  mode: readonly
limits:
  max_turns: 40
```

```bash
garuda agent check code-reviewer
garuda run --agent code-reviewer -t "Review src/api/orders.py for missing error handling"
```

### A test fixer for unattended runs

Use this when a task runs with nobody to answer questions, such as
`garuda run` in a script. In such a run every "ask" is a denial, so the
definition allows the commands the job needs, denies the ones it must never
run, and caps turns and time.

```yaml title=".agent/agents/test-fixer.yaml"
version: 1
extends: garuda/build
instructions:
  text: |
    Fix the failing test the task names. Change as little as possible.
    Never change a test to make it pass.
permissions:
  mode: smart
  rules:
    paths:
      deny: [".env", "**/*.pem"]
    bash:
      allow_prefixes: ["python -m pytest", "git status", "git diff"]
      deny: ['\bgit\s+push\b']
limits:
  max_turns: 60
  deadline_sec: 1800
```

```bash
garuda agent check test-fixer
garuda run --agent test-fixer -t "Fix the failing test in tests/test_parser.py" --check "python -m pytest -q"
```

`garuda agent show test-fixer` prints every effective value and whether it
came from this file, from `garuda/build` or from a default.

## Agents on roles and external harnesses

A [role](../workflows/roles.md) can run under an agent with
`agent: careful-coder`. A native role runs it exactly as `--agent` would. An
external harness keeps its own prompt, skills and memory, so it receives only
the agent's effort, permission mode and added instructions; any other field
is refused by name (`agent.field_unsupported`).

## Older profiles

Files without `version:` are legacy profiles and keep working unchanged, with
one exception: a legacy profile in the project (its agents directory, or any
file inside the workspace passed by path) can't turn off the completion
verifier (`enable_verifier: false`), or the acceptance contract in `eval` or
`rigorous` mode, just as a version 1 project file can't
(`agent.required_gate`). Move such a profile to your user agents directory.
Each legacy field is type-checked against the same table as its version 1
equivalent, so a wrong-typed value (`max_context_tokens: "200000"`, `tools: 0`)
is refused with `agent.invalid_value` naming the file and the legacy key, by
`garuda agent check` and before a run. A field left empty (YAML null) keeps
its default, and `tools`, `skills`, `skills_dirs` and `mcp_servers` still
accept a single name in place of a list.
`garuda agent migrate PATH` shows the version 1 form and confirms it resolves
to the same agent; `--write` replaces the file, preserves its file permissions,
and keeps an owner-only backup. A file inside the workspace (`--workspace`,
default `.`) is judged as project content: if it meets `agent.required_gate`
there, the preview says so and exits 2, and `--write` writes nothing, since
the version 1 form would be refused just the same. If the
result would behave differently, `--write` refuses; where it is only stricter,
it waits for `--accept-tightening`.

## Limits and gotchas

!!! warning "Instructions ask; permissions enforce"
    `instructions.text` is guidance to the model. For anything that must not
    happen, use `permissions.rules` ([Permissions](permissions.md#rules)).

!!! note "Most fields are for the native harness"
    On an external harness an agent sets only effort, permission mode and
    added instructions; any other field is refused by name
    ([above](#agents-on-roles-and-external-harnesses)).

!!! note "Common mistakes"
    - Lists replace when settings merge. To change a parent's tool list, use
      `tools.add` and `tools.remove`.
    - Write `memory.notes: "off"` with quotes: a bare `off` is YAML `false`.
    - `write_policy` and `hooks.*` are refused with `agent.unsupported_field`,
      not ignored.

## Next steps

<div class="grid cards" markdown>

-   :material-shield-check: **Permissions**

    ---

    The rules an agent's `permissions` block can set, and what they protect.

    [:octicons-arrow-right-24: Permissions](permissions.md)

-   :material-tools: **Built-in tools**

    ---

    Every tool you can add to or remove from an agent.

    [:octicons-arrow-right-24: Built-in tools](tools.md)

-   :material-book-open-variant: **Skills**

    ---

    Procedures an agent reads on demand.

    [:octicons-arrow-right-24: Skills](skills.md)

-   :material-source-branch: **Run an agent as a role**

    ---

    Use a definition in a workflow step.

    [:octicons-arrow-right-24: Workflows](../workflows/index.md)

</div>

More: [CLI reference: `garuda agent`](../reference/cli.md#garuda-agent-list) ·
[Configuration reference](../reference/configuration.md) ·
Tutorial: [Create your own agent](../use-cases/customize.md#create-your-own-agent) ·
[Modes](modes.md) · [Memory notes](memory.md) · [Context management](context.md) ·
[Budgets and acceptance checks](budgets-and-checks.md) ·
[Harness and workflows together](../guides/harness-and-workflows.md) ·
[Workspaces and sandboxes](workspaces.md): what the permission modes and
workspace kinds an agent sets actually protect
