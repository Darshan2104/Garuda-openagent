# External harnesses

Connect the coding harnesses you already pay for, and see in full what Garuda does and does not control on them.

!!! tip "In a hurry?"
    [Use your subscriptions](../workflows/subscriptions.md) is the short
    guide: install, log in, define a role and mix two harnesses in one flow.
    This page is the complete reference behind it.

Garuda can launch subscription-backed coding harnesses through the Agent Client
Protocol (ACP) while keeping its native model-and-tool loop as the default. The
shipped trusted catalog includes `claude`, `codex`, `cursor`, `opencode`, `pi`,
`goose`, and `omp` (oh-my-pi). This page is for anyone who wants to run tasks,
roles or flows on a harness they already pay for: how to install and log in,
how to name the harness and model in a role, what Garuda does and does not
enforce on a harness, and how sessions move between runtimes.

In the Workflows section this page answers one question: how to connect a
harness so you can use it **as a workflow role** (`harness: claude` in a role
of `garuda.yaml`), or **on its own** for a single task with
`garuda run --runtime ID`. Either way you install and log in with the
vendor's CLI first ([Vendor setup](#vendor-setup)), then name the harness and
model in a role ([Name the harness and model in garuda.yaml](#name-the-harness-and-model-in-garudayaml)).
Garuda's own loop can be a role too
([Use the native harness as a role](#use-the-native-harness-as-a-role)).

!!! abstract "At a glance"
    - You install and log in to each vendor CLI yourself. Garuda launches it but
      never reads, copies, stores, or proxies your vendor OAuth credentials.
    - The harness edits and runs commands **with its own authority**. Garuda's
      permission rules, Docker and sandbox workspaces, and completion checks do
      not confine it.
    - Garuda records the session, approvals, lease, baseline, and workspace
      changes. "Completed" means the harness ended its turn. Explicit post-run
      acceptance checks can independently verify selected criteria; the native
      completion gate does not run inside the external harness.
    - Install and log in: [Vendor setup](#vendor-setup). Quick recipes:
      [Level 7 · Advanced](../use-cases/advanced.md).

## Native and ACP behavior differ

| Behavior | Native runtime | ACP runtime |
|---|---|---|
| Controller | Garuda model loop | External harness |
| Tool permissions | Enforced by Garuda's permission engine | Harness requests can flow through the approval broker, but native tool rules don't confine the harness |
| Completion | Garuda's completion checks for the selected mode | The harness ended its turn; no native completion gate runs inside it |
| Acceptance | Authorized checks record candidate-bound verification separately from self-check | Explicit post-run checks can verify selected criteria on standalone runs; completion alone is not verification |
| Session evidence | Messages, events, baseline, delta, metrics | Normalized events, runtime segment, child record, baseline, and delta where available |
| Credentials | Provider API key for the selected model | Your vendor CLI login |

ACP execution doesn't place the harness inside a Garuda Docker or OS-sandbox
workspace. It runs as its own subprocess on the host. A role run, and a
`--runtime` run that names an external harness, refuse a `--workspace-kind`
other than `local` (`role.workspace_unsupported`) rather than run on the host.
Only
[read-only runs](#read-only-acp-runs) go into Docker. When running untrusted
code, use the vendor's controls and an independently isolated workspace. See
[Workspaces and sandboxes](../harness/workspaces.md).

## Vendor setup

This section is where you install and log in to each harness. You do both
yourself, with the vendor's own CLI; Garuda only launches it. Claude Code,
Codex and OpenCode install with npm, so first install
[Node.js 22+](https://nodejs.org/en/download) with npm and check
`node --version`.

=== "Claude Code"

    ```bash
    npm install -g @anthropic-ai/claude-code
    claude auth login     # sign in with your Claude Pro/Max account
    claude auth status    # should say "loggedIn": true
    npm install -g @agentclientprotocol/claude-agent-acp@0.110.1
    claude-agent-acp --version
    garuda runtime inspect claude
    ```

    - Runtime id `claude`. Garuda launches the ACP adapter
      `claude-agent-acp` (package `@agentclientprotocol/claude-agent-acp`),
      which drives your Claude Code install, so you need both.
    - Running `claude` and using its `/login` command logs in too. Log out with
      `claude auth logout`.
    - Pin the adapter to `0.110.1` (or `0.85.0`) to set a role's model,
      effort and harness mode. On 0.110.1, `haiku` is Haiku 5.5 with effort
      levels and `auto`; on 0.85.0 it is Haiku 4.5, with neither. Consult
      forwarding is proven only on 0.85.0.
    - Garuda checks the login with `claude -p /usage`, which calls no model,
      and, when that shows no subscription login, `claude auth status --json`.
      This needs Claude Code 2.1.330 or later; on an older one the login shows
      as not checked, and runs still start.
    - Authentication stays in the Claude Code login. Garuda doesn't pass
      `ANTHROPIC_API_KEY` or `CLAUDE_CONFIG_DIR` to the adapter, so it always
      uses your default Claude Code login.

=== "Codex"

    ```bash
    npm install -g @openai/codex
    codex login           # sign in with ChatGPT
    codex login status    # should say "Logged in using ..."
    npm install -g @agentclientprotocol/codex-acp@2.9.0
    codex-acp --version
    garuda runtime inspect codex
    ```

    - Runtime id `codex`. Garuda launches the ACP adapter `codex-acp`
      (package `@agentclientprotocol/codex-acp`, the successor of
      `@zed-industries/codex-acp`).
    - Both 2.9.0 and 2.1.1 are proven for role model, effort, and harness mode.
      Use 2.9.0 for `gpt-6.2-sol`. Codex quota-bound recovery and consult
      forwarding are proven only on 2.1.1.
    - Garuda checks the login with `codex login status`. Log out with
      `codex logout`.
    - Authentication stays in the Codex CLI login. Garuda doesn't pass
      `CODEX_API_KEY` or `CODEX_HOME` to the adapter.

=== "OpenCode"

    ```bash
    npm install -g opencode-ai
    opencode auth login   # connect the provider account OpenCode should use
    opencode auth list
    opencode --version
    garuda runtime inspect opencode
    ```

    - Runtime id `opencode`. Garuda launches `opencode acp`, OpenCode's own
      ACP subcommand; there is no separate adapter package.
    - OpenCode also works without an account, so Garuda never refuses a run
      for its login. The dashboard's **Check now** reads `opencode auth list`;
      everywhere else its login shows as `unknown`.
    - Log out with `opencode auth logout`.
    - Authentication and the model stay in OpenCode's own configuration.
      OpenCode names models `provider/model`; Garuda can't select one (see
      [Name the harness and model in garuda.yaml](#name-the-harness-and-model-in-garudayaml)).
    - Modes (OpenCode 2.3.2): `build` (default) and `plan`, both classified
      `auto`; Garuda cannot select one, so runs need `--permission-mode auto`
      (`permissions: auto` on a role) or `yolo`.
    - OpenCode can start slowly, so its version probe may take up to 20
      seconds.

=== "Cursor Agent"

    - Launch command: `agent acp`, a Cursor Agent CLI subcommand.
    - Install Cursor Agent, log in with `agent login`, then verify
      `agent --version`. Log out with `agent logout`.
    - The dashboard's **Check now** reads `agent status`; everywhere else its
      login shows as `unknown`.
    - Garuda answers `session/request_permission`. Unsupported blocking
      extensions such as `cursor/ask_question` and `cursor/create_plan` fail
      closed with a method-not-found response.

=== "Pi"

    - Launch command: `pi-acp` from the `pi-acp` package
      (`npm install -g pi-acp`). Pi itself is a separate package
      (`npm install -g @earendil-works/pi-coding-agent`); you need both.
    - Log in inside Pi's own app: run `pi` and type `/login` (`/logout` logs
      out). Then verify `pi-acp --version`.

=== "Goose"

    - Launch command: `goose acp`, a Goose CLI subcommand.
    - Install Goose, run `goose configure` and choose **Configure Providers** to
      log in, then verify `goose --version`. Goose has no log-out command.

=== "oh-my-pi (omp)"

    - Launch command: `omp acp`, omp's native stdio ACP subcommand. This is a
      separate runtime from `pi`, which launches `pi-acp`.
    - Install omp (`npm install -g @oh-my-pi/pi-coding-agent`), run `omp login`,
      then verify `omp --version`. Log out with `omp auth-broker logout`. Only
      `omp/18.16.0` was checked.
    - Authentication stays in omp's own store. Garuda never reads `~/.omp` and
      never runs `omp token` or `omp auth`.
    - Only a no-prompt check was run: launch, handshake, `session/new`, idle
      cancel and shutdown. Prompted turns, permission requests, harness modes
      and `session/load` are unverified, and `session/new` runs omp's own model
      discovery over the network. See the
      [conformance report](../development/omp-acp-conformance.md).

The exact package metadata and retrieval date behind these Node requirements
are recorded in [Install a harness](../use-cases/advanced.md#install-a-harness).

### Check that Garuda sees the login

```bash
garuda runtime list
garuda runtime inspect claude
garuda doctor --runtime claude
```

- `garuda runtime list` probes every catalog entry and prints, for each, whether
  it is `available`, its version, `auth:` (`authenticated`,
  `unauthenticated` or `unknown`), the executable it found, and setup steps
  when the executable is missing.
- `garuda runtime inspect ID` adds one login line: `logged in`, `logged out`
  with how to log in, or `login state unknown`. It is the first
  troubleshooting step for an entry that is unavailable because its
  executable is missing, it is disabled in trusted global settings, or its
  version probe failed. Add `--json` to either command for health records.
- Missing login or quota data stays `unknown`. Garuda doesn't infer it from
  credential files or assume unknown cost is zero.
- `garuda doctor` checks the harnesses your `garuda.yaml` roles and their
  fallbacks use; `--runtime ID` adds another. Each reads `harness.ok` (logged
  in), `harness.logged_out`, `harness.cli_missing`, `harness.login_unknown`
  (no documented login check), or a warning when the check timed out, failed
  or answered something unexpected.
- Only Claude Code (`claude -p /usage`, then `claude auth status --json` if it
  shows no subscription login) and Codex (`codex login status`) have a login
  check. Garuda runs it with a minimal
  environment, keeps only the conclusion (for 60 seconds), and never reads a
  credential file. Every other shipped harness shows `unknown`. The dashboard
  can also read `opencode auth list` and Cursor's `agent status` when you press
  **Check now** (`login.status` in a manifest); that answer never stops a run.
- `claude auth status` alone could log you out: within five minutes of the
  login's expiry it starts a refresh and exits without waiting for it.
  `claude -p /usage` waits. It also reads your recent session history, so on a
  machine with a lot of it the check can take several seconds. If it takes longer
  than the check allows (30 seconds in `garuda doctor`, 10 elsewhere), Garuda
  leaves it running and reports the login as not checked; a dashboard that is
  still open reads the answer at its next check. The check contacts Anthropic's usage
  endpoint, at most about once a minute per Garuda process while you are
  logged in.
- A run on a harness whose check says you are logged out stops before
  anything starts with `harness.logged_out`; see
  [Run a task directly on ACP](#run-a-task-directly-on-acp).
- The dashboard's **Providers** and **Runtimes** pages show the last recorded
  check and its age; **Refresh** runs it again
  ([Web dashboard](web-dashboard.md#providers)).
- On the dashboard's **Connections** page, **Log in** and **Log out** run the
  harness's documented command for you and re-run the check when it finishes
  ([Connections](web-dashboard.md#connections)). A manifest declares those
  commands as `login.argv` and `login.logout_argv` (and `login.device_argv` for
  a sign-in with a code); one without them shows only its `login.instructions`.

### Name the harness and model in garuda.yaml

A role says which harness runs it and, for Claude Code and Codex, which model:

```yaml title="garuda.yaml"
version: 1
roles:
  planner: {harness: claude, model_id: opus, effort: high, permissions: smart}
  coder:   {harness: codex, model_id: gpt-6.2-sol, effort: high, permissions: smart}
  helper:  {harness: opencode, permissions: auto}
```

- `harness:` is a runtime id: `claude`, `codex`, `opencode`, `cursor`, `pi`,
  `goose`, `omp`, `native`, or one you registered in
  [trusted global settings](#custom-acp-servers).
- `model_id` is used exactly as written, and the adapter must offer it in that
  session (`role.model_unavailable` otherwise):
    - Claude Code takes aliases (`default`, `opus`, `sonnet`, `haiku`, and
      `fable` on 0.110.1) or full ids such as `claude-opus-5` and
      `claude-sonnet-5`.
    - Codex takes exact model ids such as `gpt-6.2-sol` (2.9.0) or
      `gpt-5.6-sol`.
    - OpenCode, Cursor, Pi, Goose and omp take no `model_id`, `effort` or
      `harness_mode`: `garuda config check` refuses them with
      `role.options_unproven`. The harness uses the model from its own
      configuration (for OpenCode, a `provider/model` name).
- `effort` is `minimal`, `low`, `medium` or `high`, passed to the adapter as
  written. Claude Code and Codex offer `low`, `medium` and `high`.
- Model, effort and harness mode are set only on a proven adapter version
  (the pins above); on another version the run refuses with
  `role.options_unproven` before the first prompt.
- `garuda config check` validates the file; `garuda config check --probe`
  launches each harness once, without a prompt, to see what it offers.
  `garuda init --model claude=opus` proposes roles with that model.

Every key and default is in the [Configuration reference](../reference/configuration.md)
(explained in [Roles and flows: garuda.yaml](../workflows/configuration.md));
harness modes are in [A role's harness mode](../workflows/roles.md#a-roles-harness-mode).

### Use the native harness as a role

A role does not have to use an external harness. `harness: native` runs that
role's steps on Garuda's own agent loop, with its tools, permission rules,
skills and MCP servers, next to roles on subscription harnesses:

```yaml title="garuda.yaml"
version: 1
roles:
  scout:  {harness: native, model_id: openrouter/deepseek/deepseek-v4-flash-0731,
           permissions: readonly, write_policy: no-edits}
  coder:  {harness: claude, model_id: sonnet, permissions: auto}
```

- A native role calls the model provider directly, so it needs that
  provider's API key (or a local model endpoint); the other roles keep using
  their own logins. `model_id` is a provider model string, used exactly as
  written.
- A read-only native role uses Garuda's read-only tool guardrail; it needs no
  Docker image.
- `harness_mode`, `approvals.allow`, the silence limits and `long_run` apply
  to external harnesses only. A native step's artifact blocks must be in its
  final summary.

See [Roles](../workflows/roles.md#with-the-native-harness),
[Defining a flow](../workflows/defining-flows.md#with-the-native-harness) and
[The native harness](../harness/index.md).

## Run a task directly on ACP

```bash
garuda run --workspace . --runtime opencode --permission-mode auto -t "Inspect the failing tests"
```

Before the first prompt Garuda checks the permission mode the harness reports
against what the run allows, and refuses with `role.mode_unenforced` when the
mode needs more, is unknown, or is not reported. OpenCode starts in `build`,
which runs tools by your own OpenCode permission rules, so it needs
`--permission-mode auto` (or a role with `permissions: auto`); a plain
`smart` run refuses. Garuda does not classify Cursor, Goose, oh-my-pi or Pi
modes yet, so those run only with `--permission-mode yolo`. See
[A role's harness mode](../workflows/roles.md#a-roles-harness-mode).

`--check`, `--no-edits`, `--name`, `--bg`, `--deadline-sec`, `--json`,
`--trajectory` and `--isolation worktree` (its own Git worktree, as for a
native run) work with a harness. `--max-turns`, `--max-run-tokens` and
`--max-run-cost-usd` can't be enforced, because the harness runs its own tool
loop and model calls, so they refuse before anything starts (exit 2).

For a standalone ACP task, select an acceptance check explicitly:

```bash
garuda run --workspace . --runtime opencode --permission-mode auto -t "Fix the failing tests" --check "pytest -q"
```

The check runs after the harness turn and records its authority, workspace
fingerprint and outcome. A passing model review or a harness's own test claim
does not replace that receipt. Checks do not confine the harness, and selecting
them does not make check-protected flows eligible for automatic quota recovery.

```mermaid
sequenceDiagram
  participant You
  participant Garuda
  participant H as Harness process
  You->>Garuda: garuda run --runtime opencode --permission-mode auto
  Garuda->>Garuda: resolve trusted manifest, take workspace lease, record baseline
  Garuda->>H: launch the exact executable found by discovery
  H->>Garuda: approval request
  Garuda->>You: y/N on a terminal (denied and recorded when headless)
  H-->>Garuda: updates, then turn ends
  Garuda->>Garuda: record normalized events and the ending delta
  Garuda->>H: retire the process
```

Unknown, disabled, or missing runtimes are refused. So is a harness whose
documented login check says you are logged out: `--runtime ID`, `--role`,
`defaults.role` and `--bg` all stop with
`harness.logged_out: ... is not logged in. <its login hint>` (exit 2) before
anything starts, and never run natively instead. `--bg` refuses at admission;
a queued run whose harness logs out before it starts reads `refused` with that
code in `garuda sessions show`. For runs without a role,
if an installed harness fails to start and the workspace is unchanged, Garuda
moves the session once to `fallback_runtime` (native by default) and records
the reason. Role runs use their [configured pre-start fallback
chain](../workflows/roles.md#fallbacks). A startup failure in the chosen harness
ends the role run with the startup error.

### Read-only ACP runs

```bash
garuda run --workspace . --runtime codex --mode readonly -t "Explain how tests are organized"
```

Configure `harnesses.codex.confinement.image` in your user `garuda.yaml` for
this command. Any readonly request on an ACP run requires Garuda to prove
Docker confinement before starting the adapter, including for roles,
continuations, queued runs and no-edits starters. Missing or unproven
confinement returns `workspace.readonly_unenforced`. Garuda also selects
Codex's `read-only` mode or Claude Code's `default` or `plan` mode before
sending a prompt.
With confinement proven, Garuda grants one-time approval for ACP `execute`,
`read`, `search` and `fetch` requests. This lets a harness run an inspection
command even if its own sandbox cannot start inside Docker. Other kinds are
denied. The decision, kind and reason appear in `garuda sessions show` and
the trace.

[Read-only external harnesses run in Docker](../workflows/roles.md#read-only-roles-run-in-docker).
For flow steps only, Claude Code and Codex can opt in to a weaker tier without
an image (`harnesses.<id>.readonly_without_docker: copy`): the step runs on a
throwaway copy of the workspace, labelled `separated`, never confined. See
[the separated tier](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier).

## Route the initial runtime

Initial selection uses the first applicable source:

1. an explicit `--runtime` (including `--runtime native`, which pins the
   native runtime);
2. a trusted global deterministic routing rule;
3. a project rule, only when global settings authorize project routing;
4. the optional trusted classifier;
5. the configured default runtime; and
6. built-in `native`.

Global `~/.agent/settings.yaml` owns runtime manifests, rules, defaults, and the
classifier. A project may define aliases to trusted runtime IDs or opt out of
the classifier, but can't provide an executable command or broaden global
authority. The classifier receives bounded task metadata and approved
candidates, not file contents or tools, and its choice is revalidated. Details:
[Initial runtime selection](../features/routing-and-handoff.md#choose-the-starting-runtime).

Selection only runs the version and login probes of runtimes it could choose:
the one you named, or the targets of your rules, classifier candidates, and
default and fallback runtimes. A plain native run with none of these starts no
vendor CLI. Results are reused for 60 seconds from an owner-only cache beside
your global settings that keeps conclusions, never probe output.
`garuda runtime list` always probes every runtime; a probe that hangs costs at
most its timeout and then shows the version as `unknown`.

## Hand off a native session

Preview first. Without `--confirm`, nothing changes:

```bash
garuda runtime handoff --session latest --to codex
garuda runtime handoff --session latest --to codex --confirm
```

The target runs as a run with no role, at most `smart`, so its reported
permission mode must fit that. OpenCode (whose modes need `auto`) and harnesses
whose modes Garuda does not classify refuse with `role.mode_unenforced`; hand
off to Claude Code or Codex, or continue on them with a role run.

Add `--workspace` when an older native session recorded a relative workspace
and you aren't running from that directory.

Only a session the native runtime owns can be handed off. For a session an
external runtime already owns (a role run on Claude or Codex, or an earlier
handoff), the preview and `--confirm` both refuse with
`runtime.handoff_external_source`. Continue it on another runtime with
`garuda run --resume S --as RUNTIME -t ...`, which starts a linked session from
its brief.

The target must be an enabled external runtime. Handing off to `native`
refuses with `runtime.handoff_native_target` (resume the session instead), and
an unknown or disabled target with `runtime selection refused`; the preview
refuses them as `--confirm` does, exit 2.

The confirmed transaction is one-shot:

1. pause the native source;
2. checkpoint its state and capture the workspace delta;
3. start the exact target executable found during the pre-check;
4. persist the target segment and acknowledgement, then record its child;
5. close the native source;
6. send the bounded handoff package as the target's first prompt;
7. close and retire the target after its turn;
8. record the session's workspace delta, so its changed files include what
   the target changed; and
9. settle the session's status from the target's turn and that delta.

The recorded delta is cumulative from the session's start baseline: the
native segment's files plus the target's. The native segment's own evidence
(the handoff package and its baseline commit) stays as it was, and so does
the session's recorded end state: the native self-check and verification ran
on that tree, so the session brief keeps showing them as stale once the target
has changed files, and a native resume after `garuda runtime recover` still
refuses to carry the baseline over the target's changes. A failed
delivery or a failed close records no new evidence. If recording the delta
itself fails, the command still returns and prints
`workspace evidence: unavailable (<error>)`, but the session settles `failed`,
as `garuda run --runtime <id>` does, with the final message
`Handoff failed: authoritative workspace delta could not be recorded (<error>).`
and the error stored as `workspace_delta_error`. The handoff isn't undone:
ownership stays with the target, and `handoff.source_outcome` and
`target_state: closed` are kept. A later successful recording clears that
error.

!!! warning "Acknowledgement is the point of no return"
    A failure **before** acknowledgement rolls back to the native source. A
    failure **after** it is a target failure: Garuda closes the target and
    records the failure, but doesn't undo changes the target may have made. The
    session belongs to the target after acknowledgement in either case.

If the delivered turn ends normally, the target closes cleanly, and the
session's workspace delta was recorded (or is honestly not attributable, which
`garuda run --runtime <id>` also treats as `completed`), the session's status and
outcome become `completed`, even when the native source had failed.
That status is unverified: the target's own checks aren't Garuda's verification.
The session's final message becomes the target's reply. The source's earlier
result, including its final message, is kept in the handoff record as
`handoff.source_outcome`, and the native segment's events are unchanged. If
delivery or close fails, the session keeps its earlier status and the record
shows `target_state: failed`. In both cases `garuda runtime recover` reports the
session as `external`.

Handoff packages contain bounded task state, evidence references, workspace
delta context, and redacted metadata. They never contain vendor credentials,
raw secrets, or an unbounded copy of the transcript.

## Resume, recover, reclaim, and support

Every runtime command that takes `--session` accepts a full ID, the unique
prefix printed by `garuda sessions`, or `latest`. Ambiguous and missing
references fail before preview, lease acquisition, or mutation.

```mermaid
stateDiagram-v2
  [*] --> native
  native --> external: handoff --confirm
  external --> native: reclaim, once the target is proven stopped
  native --> native: resume
```

```bash
garuda runtime recover --session latest --json
garuda runtime reclaim --session latest
garuda runtime resume --session latest -t "Continue after the external run"
garuda runtime support --session latest
```

| Command | Does |
|---|---|
| `recover` | Classifies interrupted state as `resumable`, `rolled_back`, or `external`. An `external` session refuses native resume and another handoff while the target may still be acting |
| `reclaim` | Returns ownership to native. Refuses while a workspace lease, a live recorded child, or an active target state says the harness may still be running. It repairs ownership; it does not roll back external changes |
| `resume` | Continues a native session through the normal run lifecycle |
| `support` | Prints a redacted bundle with the bounded causal projection, runtime lanes, kind tallies and timing metrics. `--preview`, digest-confirmed `--capture`, and `--export` select diagnostic categories without raw transcripts |

ACP remote errors, malformed protocol, permission denial and cleanup uncertainty
retain distinct causal codes for new sessions. A remote error keeps a bounded,
one-line copy of its JSON-RPC `data` message in its text and causal detail. A
usage-limit cause (Codex's `codexErrorInfo: usageLimitExceeded`, or the harness
saying its usage limit is reached) is reported as `harness.limit_reached`, not
`Internal error`, and the session's error event records that code. A later quota recovery refusal is
shown beside the original failure when both records exist. Historical trails
whose payloads were never saved remain explicitly unavailable. Inspection and
export never launch a harness or query its login/quota state.

## Dashboard, SDK, and service surfaces

- **Dashboard:** the Runtimes board lists and inspects catalog entries, previews
  and prepares handoffs, shows workspace deltas, and runs recovery. A
  dashboard chat runs on the native harness or, picked under **Runtimes** in the
  Chat page's model list, on a ready harness through the `garuda run --runtime <harness>`
  path ([Chat on a runtime](web-dashboard.md#chat-on-a-runtime)).
- **SDK:** `SoftwareAgent(runtime="codex")` runs one ACP turn in a fresh
  harness session and returns an `AgentResult`; `run(resume=...)`,
  `resume_all_projects=` and `events=` are native-only and raise
  `OptionsUnsupportedOnRuntime` (`sdk.options_unsupported`), so use
  `Conversation` for several turns or `garuda run --resume latest -t "..."` to continue a saved
  session. The SDK starts the harness on this host in the local workspace, so
  `workspace_kind="docker"` (or any kind but `"local"`), `docker_image=` and
  `docker_host=` raise the same error on `SoftwareAgent` and `Conversation`; use
  `garuda run --runtime <id> --mode readonly` for a harness confined in Docker. An unknown runtime id raises `UnknownRuntime` (`harness.unknown`). SDK ACP runs may do at most what `smart` allows, so OpenCode and
  harnesses whose modes Garuda does not classify refuse with
  `role.mode_unenforced`. `SoftwareAgent.run` takes no approval callback: like a
  headless `garuda run --runtime claude`, it denies every harness permission request
  at once (recorded in the session), so a turn never waits on an unanswered
  ask; pass `approval_handler=` to `Conversation` to answer them. A run that
  ends by error, cancellation or timeout settles its session as `failed` or
  `cancelled`. `Conversation` can start on ACP and switch ACP-to-ACP through
  the transactional handoff path, but refuses an in-process native-to-ACP
  switch; use the CLI handoff for that.
- **Service:** the JSON-RPC server exposes runtime list, inspect, handoff,
  recover, and support methods through the same trusted catalog. Request
  payloads can't provide launch manifests.

## Consult transport

[Consults](../workflows/roles.md#consults) work today for native askers, and
an external harness can be a consult **target** (inside the Docker read-only
confinement). For an external harness to *ask*, Garuda gives it one MCP tool
through `session/new.mcpServers`. That is enabled only when all three of these
are proven for the exact adapter version:

| Requirement | Claude adapter 0.85.0 | Codex adapter 2.1.1 |
|---|---|---|
| Forwarding: the adapter starts the server and lists its tools | Supported (the probe server received `initialize` and `tools/list`) | Supported |
| Permission provenance: a tool-permission request names the server and tool in structured fields | Unknown: proving it needs a prompted call | Unknown |
| Quiescence: a documented way to pause the caller's workspace operations while a snapshot is taken | Unknown: not documented | Unknown: not documented |

Codex consult forwarding is proven only on adapter 2.1.1. Because two
requirements are unknown, external harnesses can't start consults yet.
They can still be consulted, and Garuda's native roles can consult any role.
`garuda run` with an external role that has consult targets prints
`[garuda] consult not offered: consult.transport_unsupported: <reason>` once at
start, and `garuda sessions show` repeats it, so the unused grant is visible.
Flow steps do not attach a consult host, so an ACP flow step whose role has
consult targets can't consult either. Its step session records
`consult.transport_unsupported` with the reason
`flow steps do not attach a consult host`, and `garuda flow run`, `garuda flow resume` and
`garuda flow show` print `consult not offered: …` once per step attempt.
Owned (checked) steps behave the same.
The opt-in check sends no prompt:

```bash
python scripts/capture_consult_transport.py --name claude --out tests/fixtures/consult -- npx -y -p @agentclientprotocol/claude-agent-acp claude-agent-acp
```

## Usage and limit sources

Garuda can only show a usage or limit value that a vendor documents and that
was read without a prompt or a credential file. This table records what the
installed CLIs offered when checked. **Supported** means read successfully;
**declared** means documented or present but not exercised; **unknown** means
there is no documented source, or proving one needs a prompt.

| Source | Claude Code 2.1.285 | Codex CLI 0.159.3 |
|---|---|---|
| Login status | Supported: `claude auth status --json` (`loggedIn`, `authMethod`, `subscriptionType`) | Supported: `codex login status` (text) |
| Opaque account id for binding a limit | Supported: `orgId` from `claude auth status --json` (organization-level) | Supported: `accountId` from `codex app-server` `account/rateLimits/read` |
| Plan usage windows (used fraction, window, reset) | Unknown: no documented non-interactive interface (`/usage` is interactive) | Supported: `codex app-server` `account/rateLimits/read`, a 300-minute and a 10,080-minute window, each with `usedPercent` and `resetsAt` |
| Limit-reached signal | Declared: `claude-agent-acp` fails the turn with JSON-RPC `-32603` `Internal error: You've hit your ...` and `data.errorKind: "rate_limit"` (0.110 adds `data.rateLimit`); read from the adapter source, not observed at a limit | Declared: `rateLimitReachedType` field (not observed at a limit) |
| Limit data from the ACP adapter | Declared: `usage_update._meta["_claude/rateLimit"]` (`status`, `resetsAt`, `rateLimitType`) during normal turns | Unknown: none advertised |
| Per-turn or cumulative token usage | Unknown: the adapter reports context occupancy, not per-turn tokens | Unknown: the adapter reports context occupancy, not per-turn tokens |

For native API providers, LiteLLM 1.87 forwards provider rate-limit headers
(`x-ratelimit-*`, and every header as `llm_provider-*`) in a response's
`_hidden_params["additional_headers"]`. That is declared, not exercised, since
proving it needs a paid call.

**Claude limits over ACP.** A Claude Code turn refused at its account limit
(`data.errorKind` `rate_limit`, or the CLI's own limit wording) stops as
`harness.limit_reached`, and the stop message of `garuda run` and of a flow step
says when the limit resets in UTC, for example `harness.limit_reached: You've hit
your limit ...; the five_hour limit resets at 2026-11-26 15:00 UTC (agent error
-32603)`. When the error itself carries no reset time (claude-agent-acp 0.85.0),
the reset comes from the latest `_claude/rateLimit` the adapter reported in the
same session. The session keeps only `status`, `resets_at` (epoch seconds) and
`rate_limit_type` as structured fields: in `error_limit` of the session record, in
the failure evidence, and with the session's reported usage
(`rate_limit_status`, `rate_limit_resets_at`, `rate_limit_type`). `garuda run`
exits with status 1, as it does for any failed run. A flow step stopped this way
stops the flow with `flow.quota_wait`, and its stop records the reset as
`cause.limit`. With [quota recovery](../use-cases/automate.md#claude-flows)
enabled, the flow resumes after the reported reset. That reset time is the only
Claude limit source Garuda uses: nothing is probed and no prompt is sent to
check it.

A checked flow (`--check`) stops with `flow.quota_wait` too, and its own
`garuda flow run` process waits for the reported reset and continues the flow
under its original checks
([Usage limits in checked flows](../workflows/recovery.md#usage-limits-in-checked-flows)).
`garuda flow show`, `--json` and the dashboard present a quota stop as a pause,
not a failure: the read model's `pause` is `{"kind": "quota", "reset_at",
"rate_limit_type", "resume", "action"}` (the reset and window only when the
harness reported them). `resume` is `automatic` while quota recovery waits for
the reset or while the checked flow's process waits for it (its
`flow_quota_wait` record names a live process), with `action` `resumes after
the reset`; otherwise it is `manual` and `flow show` prints ``paused on a usage
limit until <reset>; run `garuda flow resume FLOW_ID` after <reset>``. A
checked flow stopped by a limit before this release recorded `flow.step_failed`
with cause `harness.limit_reached`; it is still shown as a manual quota pause.

**Turn stop reason.** Each ACP turn records the harness's own `stopReason`
(`end_turn`, `max_tokens`, `max_turn_requests`, `refusal`, `cancelled`) as
`raw_stop_reason` on its closing event, and `approval_denied` when Garuda denied
an action in it. Claude ends a turn `end_turn` after a denial, so this flag is how a
denied turn is told apart. It changes neither the run's status nor how the turn
settles.

**Every usage report, summarized.** The usage ledger keeps the last
`usage_update` of a turn per reporting segment. Each session also keeps
`usage_summary` in its record: per segment, how many reports came, the first,
peak and last `context_used`, the last `context_size`, the last reported
`cost_usd` (cumulative, as the harness reports it) and model. Never the reports
themselves, and at most 16 segments. A flow step attempt's `measure.usage`
reads it (see [Study a flow run](../workflows/run-watch-resume.md#study-a-flow-run)). Claude Code
reports context occupancy and cost; Codex reports context occupancy only.

Codex's `getAuthStatus` app-server method can return an auth token when asked.
Garuda never calls it. A limit or usage value without a supported source stays
`unknown`, and an `unknown` or account-unbound limit never triggers a
fallback.

**Limit observations and quota fallback.** A refresh re-runs the documented status
reads (for Codex: the app-server's read-only `account/read` and
`account/rateLimits/read`; never a prompt, a credential file or `getAuthStatus`) and
records the reading with its source, the exact version, the time and a **local digest** of
the official account id (a salted hash kept only in your Garuda home; names are never
stored). Reaching a limit appends one `limit_event` to the usage ledger, however often it is
observed. Such an event may make a harness count as exhausted for **fallback** only when
all of these hold at selection time: the source is proved for this exact version; the
reading names an account and the harness is logged into the same one now; it is at most 60
seconds old; and it reports the limit reached with an explicit reset time still ahead.
Anything else, including a changed account, version or login, a stale reading, an unknown
or past reset, or a source with no account id, is shown as history and leaves the harness
eligible. An unknown reset time never bans a provider. This is what
makes a role's fallback chain skip a harness as `harness.limit_reached`, once, before the
run starts and never after a prompt has been sent.

To record another version (no prompt is sent):

```bash
python scripts/capture_usage_sources.py --out tests/fixtures/usage
```

## Environment and protocol limits

- Claude Code and Codex manifests check login with the CLI's own status command
  (`claude auth status --json`, `codex login status`); for Claude Code
  `claude -p /usage` runs first and usually answers alone. Only the conclusion is
  kept. A status command that exits non-zero is read only for its documented
  logged-out answer (`codex login status` prints `Not logged in` and exits 1),
  so `garuda runtime inspect` shows `unauthenticated`; any other failure
  stays `unknown`. Other shipped manifests declare no login check, so login shows as
  `unknown`.
- Adapter subprocesses get a minimal environment: `PATH`, `HOME`, `USER`, and
  `LANG`. `USER` is the account name, not a credential: Claude Code on macOS
  finds its Keychain login by it and reports logged out without it. Provider
  API-key variables and custom vendor config-directory variables are not
  forwarded.
- Garuda drives its own ACP subset: initialize, session creation, prompt,
  cancel, normalized updates, and permission requests. Vendor-specific model
  lists, modes, images, and blocking extensions outside that subset aren't
  supported automatically.
- Discovery binds launch to the resolved absolute executable. Replacing the
  file at that path can still replace what runs; executable binding is not a
  sandbox.
- Repository tests use strict fake ACP servers. Real vendor compatibility checks
  are opt-in because they need an installed, authenticated CLI and may consume
  subscription quota.

## Exercised adapter capabilities

Advertising a method is not proof that it works. This table records what the
adapters did when exercised, captured without sending a prompt (so no model
turn and no subscription quota was used). **Supported** means it was exercised
and worked; **declared** means it is advertised but not proven here;
**unknown** means it is not advertised or needs a prompt to prove.

| Capability | Claude adapter `@agentclientprotocol/claude-agent-acp` 0.110.1 and 0.85.0 | Codex adapter `@agentclientprotocol/codex-acp` 2.9.0 and 2.1.1 | When not supported |
|---|---|---|---|
| Model selection | Supported: `session/set_config_option` id `model`; values are aliases such as `opus`, `sonnet`, `haiku`, `default`, or full ids such as `claude-opus-5`. `haiku` is Haiku 5.5 on 0.110.1 and Haiku 4.5 on 0.85.0 | Supported: id `model`; values are exact model ids, including `gpt-6.2-sol` on 2.9.0 | Refuse before the prompt |
| Effort selection | Supported: id `effort` (category `thought_level`): `default`, `low` … `max` | Supported: id `reasoning_effort`: `low` … `ultra` | Refuse before the prompt |
| `session/close` | Supported | Supported | Close the process |
| `session/load` | Declared; an unprompted session isn't persisted, so load is unproven | Declared; load of an unprompted session returned an internal error | Start a linked session from a brief |
| `session/resume` | Declared | Declared | Start a linked session from a brief |
| Stdio MCP servers in `session/new` | Supported (an `mcpServers` list is accepted) | Supported | No MCP tools for that session |
| HTTP MCP servers | Declared | Declared | Not used |
| Permission mode selection | Supported: id `mode`; every value (`default`, `acceptEdits`, `plan`, `auto`, `bypassPermissions`) selected and reported back | Supported: id `mode`; every value (`read-only`, `workspace-write`, `agent`, `agent-full-access`) selected and reported back | Named modes and mapped readonly modes require a proven adapter version |
| `usage_update` accounting | Context snapshot each turn on both versions: `used`, `size`, an estimated `cost` in USD and the model that ran (`_meta`), observed with a prompt ([recordings](../development/session-recordings.md)). | Context snapshot each turn on both versions: `used`, `size`, observed with a prompt. | Recorded as snapshots, never summed or counted as turns |

Both adapters also advertise permission modes that bypass approval (Claude
`bypassPermissions`, Codex `agent-full-access`). Garuda never selects these
on its own; a role may name one only under `permissions: yolo`. See
[A role's harness mode](../workflows/roles.md#a-roles-harness-mode) for every mode,
what it needs and the defaults.

The captures are kept as redacted fixtures under `tests/fixtures/acp/`. To
record another version, run the opt-in capture. It sends no prompt:

```bash
python scripts/capture_acp_capabilities.py --name claude --out tests/fixtures/acp/claude -- npx -y -p @agentclientprotocol/claude-agent-acp claude-agent-acp
python scripts/capture_acp_capabilities.py --name codex --out tests/fixtures/acp/codex -- npx -y -p @agentclientprotocol/codex-acp codex-acp
```

Proving `session/load`, `session/resume` and usage reporting needs one small,
separately approved prompted session per adapter version.

`garuda run --resume S` on a session of an ACP runtime uses the agent's own
`session/load` only for an adapter version with a successful load proof and a
handshake that declares `loadSession`. For the versions above, Garuda starts
a new, linked session on the same runtime with `S`'s brief attached
(`resume_mode: brief`). `--as RUNTIME` continues on another runtime the same way.

## Custom ACP servers

Register any compatible stdio ACP server in trusted global settings. An entry
with a shipped ID replaces that shipped manifest:

```yaml title="settings.yaml"
runtimes:
  - runtime_id: my-agent
    kind: acp
    command: [my-agent-acp]
    version: "1"
    capabilities: [prompt, cancel]
    version_args: [my-agent-acp, --version]
    setup: Install my-agent-acp and authenticate with its own CLI.
    # What each of its permission modes may do without asking (#732).
    modes: {ask: readonly, edit: smart, auto: auto, full: yolo}
disabled_runtimes: [codex]
```

A version probe may take 10 seconds. For a CLI that starts slowly, set
`version_timeout_sec` (greater than 0, at most 60) on its manifest; it applies
only to the version probe. The shipped OpenCode manifest uses 20. A probe that
runs out of time shows `version: unknown` with a `version probe timed out`
warning in `garuda runtime list` and `garuda runtime inspect`; the runtime stays
available.

Garuda checks the mode a custom server reports before every first prompt. It
cannot know what a new server's modes allow, so without `modes:` such a server
runs only with `--permission-mode yolo` (or a `permissions: yolo` role). With
`modes:`, its reported mode must need no more than the run allows, as for the
shipped harnesses; `modes:` cannot change the classification Garuda ships for
Claude Code, Codex or OpenCode.

To run a shipped harness on another adapter binary, for example a newer
Claude Code adapter installed outside `PATH`, replace its manifest with the
same `runtime_id` and an absolute `command`. Keep the `version_args`,
`version_pattern`, `version_timeout_sec` and `auth_probe` fields, so Garuda can
still read the version and login. Role options are proven per exact version, and
the version that adapter reports is the one that is checked. `garuda runtime inspect` shows a
`generic adapter` warning for a command other than the shipped one.

```yaml title="settings.yaml"
runtimes:
  - runtime_id: claude
    kind: acp
    command: [/opt/acp-next/node_modules/.bin/claude-agent-acp]
    version: unknown
    capabilities: [prompt, cancel]
    version_args: [/opt/acp-next/node_modules/.bin/claude-agent-acp, --version]
    version_pattern: '^(\d+\.\d+\.\d+)'
    auth_probe: {argv: [claude, auth, status, --json],
                 authenticated_pattern: '"loggedIn":\s*true',
                 unauthenticated_pattern: '"loggedIn":\s*false'}
    setup: Install claude-agent-acp under /opt/acp-next.
```

A launch command is set only here, in trusted global settings. The
`harnesses` section of `garuda.yaml` has no `command` key: it configures how
roles use a harness, and a project file can change parts of it.

Project `.agent/settings.yaml` may add `runtime_refs` aliases to these IDs but
can't declare commands. Generic adapters get no vendor-specific guarantees
beyond Garuda's supported ACP subset.

Garuda can also serve its native runtime as the agent side of a stdio ACP
editor session:

```bash
python -m garuda.acp.server --workspace /path/to/workspace
```

`--driver echo` is reserved for protocol tests.

## Optional live compatibility check

Run one handshake-only smoke check for an installed harness:

```bash
GARUDA_LIVE_HARNESS=opencode pytest tests/test_live_harness.py -q
```

The vendor CLI must already be installed and logged in. An unavailable CLI is
an explicit skip; an installed but unauthenticated or incompatible CLI fails the
opted-in check. CI doesn't set this variable or consume a subscription.

## Next steps

<div class="grid cards" markdown>

-   :material-account-key: **Use your subscriptions**

    ---

    The short guide: connect a harness and mix subscriptions in one flow.

    [:octicons-arrow-right-24: Connect them](../workflows/subscriptions.md)

-   :material-rocket-launch: **Your first flow**

    ---

    Run a plan → build → review flow on Claude Code or Codex.

    [:octicons-arrow-right-24: Run it](../workflows/first-flow.md)

-   :material-cog: **Configuration**

    ---

    Roles, harness modes, approvals and fallbacks in `garuda.yaml`.

    [:octicons-arrow-right-24: Configuration](../workflows/configuration.md)

-   :material-transit-connection-variant: **How ACP works**

    ---

    How Garuda drives another harness over ACP.

    [:octicons-arrow-right-24: How it works](../how-it-works/acp.md)

</div>

Quick recipes for installing harnesses and handing off sessions are in
[Level 7 · Advanced](../use-cases/advanced.md).
