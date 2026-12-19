# How a tool call gets screened

The path a native tool call takes from the model's request to allow, ask or deny, and what happens to an "ask" while it waits for an answer.

```mermaid
flowchart TD
  req["The model asks for a tool call"] --> tool{"Does a tool rule or the mode deny this tool?"}
  tool -- "deny" --> denied["Denied: the model gets an error result"]
  tool -- "no" --> args["Screen the arguments: command text and paths"]
  args --> strict{"Strictest of the tool and argument decisions"}
  strict -- "deny" --> denied
  strict -- "ask" --> broker["Approval broker: park the request, wait for one answer"]
  strict -- "allow" --> run["Before-tool hooks, then the tool runs"]
  broker -- "allowed" --> run
  broker -- "denied, timeout or disconnect" --> denied
  click tool "../../harness/permissions/#permission-modes" "Permission modes"
  click args "../../harness/permissions/#rules" "Rules"
  click broker "../../harness/permissions/#who-answers-ask" "Who answers ask"
  click run "../../harness/hooks/#hook-events" "Hook events"
```

## In one paragraph

Before a native tool call runs, one permission engine decides whether to allow it, ask a person, or deny it. It looks at the tool itself, then at the call's arguments: the command text and every path it names. When several rules apply, the strictest one wins. An "ask" is parked with the session's approval broker until someone answers; no answer counts as a denial. The model always gets a result, so a denied call does not end the run.

**In brief**

- One `PermissionEngine` per run (`garuda/core/permissions.py`) screens every native tool call before it runs. It returns one of three decisions: `allow`, `ask` or `deny`.
- Rules come from the agent definition, the permission mode, the CLI, and a fixed set of built-in patterns. When several apply, the strictest wins: deny beats ask, ask beats allow.
- Shell commands get two screens: one on the command text, and one on the paths it mentions.
- An "ask" goes to the session's approval broker, which parks it, waits for one answer, and records the outcome. No answer means deny.
- These rules screen a call's *arguments*. They are guardrails, not a sandbox. For a real boundary, use a Docker workspace (see [how workspaces isolate commands](workspaces.md)).

## Where the rules come from

| Source | What it sets |
| --- | --- |
| Agent definition | `permission_mode`, plus `tool_rules`, `path_rules` and `bash_rules` (in a version 1 definition: `permissions.mode` and `permissions.rules.tools`, `.paths`, `.bash`) |
| Run mode | `--mode readonly` forces the permission mode to `readonly`, even over the profile (`garuda/core/modes.py`) |
| CLI flag | `--permission-mode` is applied after the mode preset, so it wins |
| Built-in patterns | Deny and ask regexes in `garuda/core/permissions.py`, always on in `smart` |
| Parent run | A subagent is screened by its own engine *and* its parent's (`DelegatedPermissionEngine`) |

A definition might carry rules like these (legacy YAML form):

```yaml
permission_mode: smart
tool_rules:
  web_fetch: ask
path_rules:
  deny: ["**/*.env", "secrets/**"]
  ask: ["migrations/**"]
bash_rules:
  deny: ["git push --force"]
  allow_prefixes: ["git status", "pytest"]
  ask: ["docker "]
```

`tool_rules` map a tool name to `allow`, `ask` or `deny`. `path_rules` are glob patterns. In `bash_rules`, `deny` and `ask` are regular expressions and `allow_prefixes` are literal command prefixes. The loader refuses a rule value it does not recognise, and a `browser:<action>` key naming an unknown action.

## The four modes

The mode decides what happens when no specific rule applies.

| Mode | Paths | Shell commands | Write tools |
| --- | --- | --- | --- |
| `smart` (default) | Path rules apply | Full command screen | Allowed unless a rule says otherwise |
| `readonly` | Path rules apply; writes denied | Only side-effect-free inspection commands | Denied |
| `auto` | Not screened | Not screened | Allowed |
| `yolo` | Not screened | Not screened | Allowed |

Inside the engine, `auto` and `yolo` take the same path. In both, `tool_rules` still apply, so a `deny` or `ask` for one tool still holds. The two names differ only where modes are ranked against each other, for example as a ceiling (`readonly` < `smart` < `auto` < `yolo`).

In `readonly`, the shell is not simply switched off. A command is allowed when the same quote-aware, fail-closed allowlist the completion gate uses (`is_side_effect_free` in `garuda/core/evidence.py`) recognises it as inspection: no redirect, no backgrounding, no substitution, no `sudo`. Interpreters, build tools and scripts are denied. Tools such as `write_file`, `edit`, `tmux_exec`, `bash_background` and `code_cell` are in `READONLY_DENIED_TOOLS` and are refused outright.

## The decision, step by step

The diagram at the top of the page shows the whole path. `PermissionEngine.decide` works in this order:

1. **The tool itself.** If `tool_rules` names the tool, that rule is the tool decision, in any mode. Otherwise `readonly` denies the tools in `READONLY_DENIED_TOOLS`, and everything else is allowed at this stage. A deny here ends the decision.
2. **The arguments.** What is screened depends on the tool:
    - Shell tools (`bash`, `bash_background`, `tmux_exec`): the command screen below, plus the path screen on every path-like word in the command, plus the `cwd` argument.
    - Search tools (`grep`, `glob`, `ls`, `lsp`): their path and pattern arguments, as reads.
    - File tools: the `path` argument, as a read or a write.

    Before any of these screens, in every mode, a shell tool's `command` or `cwd` or a file tool's `path` that is not a string, and any screened argument containing a NUL byte, is denied with a reason that names it (`Permission denied for bash: `command` must be a string`). The model gets that as the tool result and the run continues. A `null` `command` or `cwd` still counts as absent.
3. **Combine.** The result is the strictest of the tool decision and the argument decision. So a command screen can never quietly downgrade a configured `bash: ask` to allow.

The `browser` tool has its own split: read actions such as `read_page` are allowed, act actions such as `click` or `evaluate` ask (or are allowed under `auto` and `yolo`), and `readonly` denies act actions even when a rule allows them.

### The command screen

For a shell command in `smart` mode, `check_command` runs these checks in order. It looks at both the command as written and the command with backslash-newline continuations joined.

1. **Root removal.** A token-level check denies `rm` of `/`, `~` or a bare variable that could expand to them. If the command cannot be tokenised completely, the result is at least ask.
2. **Deny patterns.** Your `bash_rules.deny` regexes, then the built-in ones: recursive forced `rm` of root in any flag spelling, formatting a disk with `mkfs` in any spelling (`mkfs -t ext4`, `mkfs.<type>`, `/sbin/mkfs`) or `mke2fs`, `dd` writing to a `/dev/` target, and the classic fork bomb.
3. **Uncertainty.** If step 1 could not tokenise the command, stop at ask. An allow prefix cannot override uncertainty.
4. **Allow prefixes.** If the command starts with one of your `allow_prefixes` and the rest is plain arguments, allow. A tail with `;`, `|`, `&`, a redirect, `$(` or a backtick does not count, so `git status && curl … | sh` falls through.
5. **Ask patterns.** Your `bash_rules.ask` regexes, then the built-in ones: any recursive `rm` (wherever the flag sits, so `rm ./build -r` asks too), `dd` reading from `/dev/`, `mkswap`, `wipefs`, `sudo`, `chmod`, `chown`, and running a `curl` or `wget` download with a shell or Python: piped in (even by path, such as `| /bin/sh`, or behind `sudo`, `env`, `command`, `exec` or `nohup`) or fed through `<(…)`, `$(…)` or backticks (`bash <(curl …)`).
6. **Default.** Allow.

Because deny runs before allow prefixes, a deny pattern cannot be bypassed by a prefix.

### The path screen

`check_path` is skipped under `auto` and `yolo`. Otherwise path deny rules are checked first, then ask rules. The path is compared in its normalised workspace-relative forms (relative to the call's `cwd` when one is given), including physical aliases of the workspace root. A relative rule only screens paths inside the workspace; an absolute rule can match any path. In `readonly`, any write is then denied.

The same rules apply to shell operands, so a `**/*.env` deny rule covers `read_file(".env")`, `ls` and `grep` on it, and `cat .env` alike. A path attached to an option or key (`--file=.env`, `-a.env`, `if=.env`) is screened too.

## What happens to each decision

The tool runner (`garuda/core/tool_runner.py`) acts on the result:

- **Deny.** The call is not run. A `permission_ask` event is written with `"approved": false`, the tool name, call id and reason, and the model gets an error result naming the reason.
- **Allow.** Before-tool hooks run next. If a hook rewrites the call, the rewritten call is screened again from the start: approval of the original arguments does not cover new ones.
- **Ask.** The engine calls its approval handler. In a run started through Garuda's runner, that handler is the session's approval broker.

## Parked approvals

The broker (`garuda/acp/broker.py`) is the single path for every approval, native and ACP alike. When an ask arrives it:

1. **Parks** a request with an approval id, the action, a fingerprint of the permission ceiling, an expiry and a SHA-256 digest of all of those.
2. **Publishes** it as `<id>.request.json` in the session's `approvals/` directory, so other processes can see it (`garuda/acp/approval_channel.py`).
3. **Waits** for the first answer, from whichever channel is attached.
4. **Records** the outcome once, in `<id>.decision.json` and in the session metadata. If the record cannot be written, the call is denied: Garuda never acts on a decision it could not audit.

Who answers depends on how the run started:

| Run | Answerer | Result of an ask |
| --- | --- | --- |
| `garuda chat` in a terminal, `smart` profile | A y/N prompt | Your answer |
| `garuda run` with no terminal answerer | Deny-all | Denied at once, and recorded |
| Background flow step, ACP server session | None attached | Stays parked until answered from the dashboard or a command, or until it times out |

A parked request waits 300 seconds by default. For background flow steps the wait is `approvals.park_timeout_sec` in `garuda.yaml`. The outcomes are `allow`, `deny`, `timeout`, `disconnected` and `cancelled`; only `allow` lets the call run.

To answer from another shell, list what is parked and answer by id:

```bash
garuda approvals list <session>
garuda approvals answer <session> <approval-id> --allow
```

A file answer is accepted only if it names the right session, approval id, digest and nonce, arrives before the expiry, and the permission ceiling has not changed since the request was parked. A replayed, modified or late answer is a denial, recorded with its reason.

## Subagents

A subagent started with `invoke_subagent` gets a `DelegatedPermissionEngine`. Every call is decided by the child's own engine and by the parent's effective engine, and the strictest decision wins. An ask goes to the parent's approval handler exactly once. Allow prefixes are never merged across the two, so a parent's ask still asks even when the child's prefixes would allow the command.

## Why it works this way

- **Strictest wins.** Combining sources by precedence (deny > ask > allow) means adding a rule can only make a run safer. No source can widen what another one narrowed.
- **Deny before allow.** Checking deny patterns before allow prefixes, and refusing chained tails, keeps a convenience rule like `git status` from becoming a way to run anything after it.
- **Fail closed.** No answerer, a timeout, a lost requester, an audit write failure or an unparseable command all end in deny or ask, never in allow.
- **Honest limits.** The engine docstring states the gap plainly: argument screening cannot see a command's results, so `grep '' .` can still print a denied file. That is why `docs/ARCHITECTURE.md` lists permission rules as guardrails and Docker as the confinement boundary.

## Next steps

<div class="grid cards" markdown>

-   :material-layers-triple: **Next explainer: how the harness manages context**

    ---

    What the model sees on each call, and what happens when the window fills.

    [:octicons-arrow-right-24: Read it](context.md)

-   :material-shield-key: **How-to: permissions**

    ---

    Pick a mode, write rules, and answer asks from a terminal or the dashboard.

    [:octicons-arrow-right-24: Permissions](../harness/permissions.md)

-   :material-hook: **How-to: hooks**

    ---

    Run your own command before or after a tool call.

    [:octicons-arrow-right-24: Hooks](../harness/hooks.md)

-   :material-docker: **How workspaces isolate commands**

    ---

    Rules are guardrails. A sandbox or container is the real boundary.

    [:octicons-arrow-right-24: Read it](workspaces.md)

</div>

Also: [how the native harness runs a task](native-harness-loop.md), [how Garuda drives another harness over ACP](acp.md).
