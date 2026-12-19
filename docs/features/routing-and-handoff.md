# Routing and handoff

Choose which runtime a session starts on, skip a harness that has reached its limit, and move a session to another runtime later.

A Garuda session runs on one **runtime** at a time: the native harness
(`native`) or an external harness such as `claude` or `codex`. This page covers
how Garuda picks the runtime a session starts on, how a role skips a harness
whose usage limit is reached, and how you move a session to another runtime
later.

## When to use it

- Certain kinds of tasks should always start on a particular runtime: use
  [routing rules](#choose-the-starting-runtime).
- A role's main harness sometimes hits its plan limit: give the role a
  [fallback](#skip-a-harness-at-its-limit).
- A native session did the groundwork and Codex or Claude Code should finish
  it: [hand it off](#hand-off-a-native-session), or
  [continue it elsewhere](#continue-on-another-runtime).

## Before you start

- For `claude`, `codex` and other external runtimes: the harness installed and
  logged in with its own CLI. See
  [Connecting harnesses over ACP](../guides/external-harnesses.md).
- For `native`: a provider API key.

## Quick example

```bash
garuda runtime list
garuda run --runtime codex -t "Fix the failing tests" --check "python -m pytest -q"
garuda run --resume latest --as claude -t "Finish the remaining TODOs"
```

The first command shows what is installed. A harness that is not installed
reads like this, with the install steps in its warning:

```text title="What you should see"
claude (acp): unavailable
  version: unknown
  auth: unknown
  capabilities: cancel, prompt
  warning: executable not found: claude-agent-acp. 1. Install Node.js 22+ and Claude Code, then authenticate with your Claude Pro/Max login. …
```

The second runs one task on Codex. The third starts a new session on Claude
Code that continues from the last one.

## Choose the starting runtime

`garuda run` picks the starting runtime from the first source that applies:

```mermaid
flowchart LR
  a["--runtime ID or --role"] --> b["Trusted global rule"] --> c["Project rule<br/>(only if trusted)"] --> d["Optional classifier"] --> e["default_runtime"] --> f["native"]
```

`--runtime ID` pins the runtime, including `--runtime native`. A role
(`--role NAME`, or `defaults.role` in `garuda.yaml`) runs on its own harness.
Without either, rules in your global `~/.agent/settings.yaml` may choose:

```yaml title="~/.agent/settings.yaml"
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
```

| Key | Meaning |
|---|---|
| `default_runtime` | Used when nothing else selects one |
| `fallback_runtime` | Where a session moves once if an installed harness fails to **start** and the workspace is unchanged (native by default; the native run then uses your API key) |
| `trust_project_routes` | `true` lets rules in a project's `.agent/settings.yaml` apply; otherwise they are only recommendations |
| `rules[]` | `id`, `runtime`, `priority` (higher wins, then file order) and `when` |
| `rules[].when` | Conditions that must all match: `agents`, `modes`, `tags`, `capabilities`, `workspace_kinds`, `permission_ceilings`, `languages`, `marker_files`, `task_substrings`, `task_globs`, `path_globs`, and (global rules only) `task_regexes` |
| `classifier` | Optional: a model picks among approved runtimes when no rule matches. Its answer is rechecked; any doubt uses `default_runtime` |

Unknown keys fail closed. `garuda doctor` validates this section. Routing
picks only the **starting** runtime; it never moves a running session.

A project may propose rules in its `.agent/settings.yaml`. They apply only
when your global settings set `trust_project_routes: true`, and they cannot
use `task_regexes` or name a runtime command. A project may also define
aliases to runtimes you already trust.

### The classifier

The classifier is consulted only when no `--runtime`, role or rule chose a
runtime. It is off unless your global settings turn it on:

```yaml title="~/.agent/settings.yaml"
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

- **Input:** the task text, agent, mode, language, marker-file names, and the
  approved candidates with their capabilities. No tools and no file contents.
- **Output:** rechecked. An invalid, low-confidence, incapable or timed-out
  answer uses `default_runtime`.
- **Model:** the `collection` model of your default model binding (or the
  alias named by `model_binding`). Without a collection model the classifier is
  skipped unless `allow_reasoning_fallback: true`. With no model binding at
  all, it is skipped.
- **Cost:** one call, with thinking settings dropped so `max_output_tokens`
  holds.
- **Project opt-out:** a project's `.agent/settings.yaml` may only turn it off,
  with `routing: {classifier: false}`.

`garuda sessions show SESSION --json` records how the runtime was chosen as
`initial_selection`. A start taken from a role's `fallback:` chain says
`source: fallback`, names the primary harness in `fallback_from`, and lists the
skipped candidates and why in `rationale`.

## Skip a harness at its limit

A role with `fallback:` in `garuda.yaml` starts on the next harness in its list
when its main one is missing, logged out, no longer offers the model, or has a
reached usage limit. Garuda treats a limit as reached only when all of these
hold when it picks a harness:

- the limit source is proven for that exact CLI version (today: Codex's
  rate-limit read; Claude Code has no documented source, so its limit is always
  *unknown*);
- the reading names the account you are logged in with and is at most a minute
  old;
- it says the limit is reached, with a reset time still ahead.

An unknown limit never blocks a harness. The choice is made once, before the
first prompt. For a flow already stopped by a limit, see
[scheduled recovery](scheduled-recovery.md).

### Example: a coder that moves to Claude Code when Codex is used up

Use this when one subscription often runs out in the middle of the day:

```yaml title="garuda.yaml"
roles:
  coder:
    harness: codex
    model_id: gpt-5.6-sol
    fallback: [{harness: claude, model_id: sonnet}]
```

```bash
garuda run --role coder -t "Add a /health endpoint and a test for it"
garuda sessions show latest --json
```

When the run started on the fallback, `initial_selection` in the JSON says
`source: fallback`, names Codex in `fallback_from` and gives the reason.
[Fallbacks](../workflows/roles.md#fallbacks) explains the order and what an entry keeps from the role.

## Hand off a native session

`garuda runtime handoff` moves a native session to an external harness in one
transaction: pause and checkpoint the native session, capture workspace
changes, start the harness, and send it a handoff package (bounded task state,
evidence references and the changes; never credentials or the full transcript).
A failure before the harness acknowledges rolls back to native.

```bash
garuda runtime handoff --session latest --to codex
garuda runtime handoff --session latest --to codex --confirm
```

The first command only previews. The preview refuses the same targets
`--confirm` does, and every refusal exits `2` with the reason on stderr, so a
script can tell a refused handoff from one that happened.

| Refusal | When |
|---|---|
| `runtime.handoff_external_source` | An external runtime already owns the session |
| `runtime.handoff_native_target` | The target is the native runtime |
| `runtime.handoff_not_external` | The target resolves to a runtime that is not external |
| `runtime selection refused` | The target is unknown or disabled |

## Continue on another runtime

`garuda run --resume SESSION --as RUNTIME` starts a **new, linked** session on
another runtime, seeded with the old session's brief (task, state, changed
files, checks and final answer; never the transcript). It works for native and
harness sessions.

```bash
garuda run --resume latest --as claude -t "Finish the remaining TODOs"
```

`--as` needs `--resume` (`session.as_needs_resume`). It ignores
`defaults.role`; a `--role` must be on the same harness (`config.conflict`
otherwise).

## Recover, reclaim and resume

| Command | Does |
|---|---|
| `garuda runtime recover --session SESSION` | Classifies the session `resumable`, `rolled_back` or `external`, and releases leases and capacity slots a dead run still held once no process it started is alive. `--json` for a report |
| `garuda runtime reclaim --session SESSION` | Returns an `external` (handed-off) session to native once the harness is proven stopped. It does not undo the harness's changes |
| `garuda runtime resume --session SESSION -t "…"` | Continues a native session with a new task (API key needed) |
| `garuda runtime list`, `garuda runtime inspect ID` | Which runtimes are installed, their versions, login and limit readings (`--json` available) |
| `garuda runtime support --session SESSION` | A redacted diagnostic bundle; `--select`, `--preview`, `--capture`, `--export` narrow and save it |

`garuda runtime` subcommands take a session id, unique prefix or `latest`, not
a name.

## Consults and advisors

These are not routing. A **consult** lets one role ask another a read-only
question during a run (`consult:` on a role); an **advisor** gives a native
agent a second opinion at checkpoints (`advisor:` in an agent definition). See
[Let one role ask another](../use-cases/teams.md#let-one-role-ask-another) and
[Get an advisor's second opinion](../use-cases/teams.md#get-an-advisors-second-opinion-when-a-run-keeps-failing).

## Limits and gotchas

!!! warning "An external harness has its own permissions"
    An external harness runs as its own process with its own permissions.
    Garuda's modes, sandboxes and completion gates do not apply inside it.

- Handoff starts from a **native** session. To move a harness session, use
  `--resume --as`.
- In the Python SDK, `Conversation.switch_runtime()` moves an ACP conversation
  to another harness; see [External harnesses from Python](../sdk/external-harness.md).

## Next steps

<div class="grid cards" markdown>

-   :material-school: **Tutorial: Level 7 · Advanced**

    ---

    Handoffs, fallbacks and routing rules as recipes you can copy.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/advanced.md)

-   :material-connection: **Connecting harnesses over ACP**

    ---

    Install and log in to Claude Code, Codex and the other harnesses.

    [:octicons-arrow-right-24: External harnesses](../guides/external-harnesses.md)

-   :material-restore: **Recovery after a stop**

    ---

    What to do when a flow or a session stops part way.

    [:octicons-arrow-right-24: Recovery](../workflows/recovery.md)

-   :material-cog-outline: **How ACP works**

    ---

    How Garuda drives another harness, and what it records.

    [:octicons-arrow-right-24: How it works](../how-it-works/acp.md)

</div>

More: [resume a conversation](../harness/sessions.md#resume-a-conversation)
and the [runtime commands](../reference/cli.md#runtimes).
