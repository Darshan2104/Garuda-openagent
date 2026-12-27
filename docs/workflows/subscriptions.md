# Use your subscriptions

Run a workflow on the coding-agent subscriptions you already pay for, with no API key.

<span class="gd-pill gd-pill--brand">No API key</span>

## What this means

You already have a login for Claude Code, Codex or another coding agent.
Garuda can use it as a **role** in a workflow:

- Garuda starts the vendor's own command-line program on your machine and
  talks to it over the **Agent Client Protocol (ACP)**. That program is called
  a **harness** here.
- The harness uses **its own login**, the one you made with the vendor's CLI.
  Garuda never reads, copies or stores it, and passes no API key to it.
- Each step of a flow is one session on that harness. It counts against your
  plan like any other use of that tool.

```mermaid
flowchart LR
  you(["garuda flow run"]) --> garuda["Garuda<br/>runs the steps, keeps the record"]
  garuda -- "ACP" --> claude["Claude Code CLI<br/>your Claude login"]
  garuda -- "ACP" --> codex["Codex CLI<br/>your ChatGPT login"]
  garuda -- "ACP" --> other["OpenCode and others<br/>their own login"]
  claude --> repo[("your checkout")]
  codex --> repo
  other --> repo
  click garuda "../../how-it-works/acp/" "How Garuda drives another harness over ACP"
```

## Before you start

- Garuda installed: `garuda --version` prints a version. See
  [Install and first run](../guides/getting-started.md).
- A paid plan or login for at least one coding agent below.
- [Node.js 22+](https://nodejs.org/en/download) with npm, for Claude Code,
  Codex, OpenCode and Pi (`node --version`).
- A Git checkout with at least one commit to work in.

## Quick example

Use this when Claude Code is already installed and logged in. One role, one
task, no API key. Save the file as `~/.agent/garuda.yaml`:

```yaml title="garuda.yaml"
version: 1
roles:
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto
```

```bash
garuda runtime inspect claude
garuda run --role coder -t "Add a /health endpoint that returns 200, with a test"
```

The rest of this page sets up each harness and then mixes two of them in one
flow.

## Connect a harness

Pick the tab for each subscription you have. Every tab has the same five
parts: install, log in, check, define a role, choose a model.

You can also log in from a browser: the dashboard's
[Connections](../guides/web-dashboard.md#connections) page has **Log in**,
**Log out** and **Switch account** for each harness whose vendor has a command
for it, and shows the steps to follow for Pi and Goose.

=== "Claude Code"

    **1. Install** Claude Code and the ACP adapter Garuda launches
    (`claude-agent-acp`). You need both.

    ```bash
    npm install -g @anthropic-ai/claude-code
    npm install -g @agentclientprotocol/claude-agent-acp@0.110.1
    claude-agent-acp --version
    ```

    **2. Log in** with your Claude Pro or Max account.

    ```bash
    claude auth login
    claude auth status
    ```

    To log out later, run `claude auth logout`.

    **3. Check that Garuda sees it.**

    ```bash
    garuda runtime inspect claude
    ```

    ```text title="What you should see"
    claude (acp): available
      version: 0.110.1
      auth: authenticated
      executable: /usr/local/bin/claude-agent-acp
      capabilities: cancel, prompt
    claude: logged in
      quota: shown only when the harness reports it
      subscription use is governed by the vendor's policy
    ```

    The version and the path are your own. `auth: unauthenticated` means you
    are logged out; the next line then says how to log in.

    **4. Define a role.**

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: claude
        model_id: sonnet
        effort: high
        permissions: auto
    ```

    **5. Choose a model.** `model_id` is used exactly as written. Claude Code
    takes the aliases `default`, `opus`, `sonnet` and `haiku` (and `fable` on
    adapter 0.110.1), or a full id such as `claude-opus-5`. `effort` is `low`,
    `medium` or `high`. Garuda sets the model, effort and mode only on adapter
    versions where that was proven: 0.110.1 and 0.85.0.

=== "Codex"

    **1. Install** the Codex CLI and the ACP adapter Garuda launches
    (`codex-acp`).

    ```bash
    npm install -g @openai/codex
    npm install -g @agentclientprotocol/codex-acp@2.9.0
    codex-acp --version
    ```

    **2. Log in** with your ChatGPT account.

    ```bash
    codex login
    codex login status
    ```

    On a machine without a browser, use `codex login --device-auth`. To log
    out later, run `codex logout`.

    **3. Check that Garuda sees it.**

    ```bash
    garuda runtime inspect codex
    ```

    ```text title="What you should see"
    codex (acp): available
      version: 2.9.0
      auth: authenticated
      executable: /usr/local/bin/codex-acp
      capabilities: cancel, prompt
    codex: logged in
      quota: shown only when the harness reports it
      subscription use is governed by the vendor's policy
    ```

    **4. Define a role.**

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: codex
        model_id: gpt-6.2-sol
        effort: high
        permissions: auto
    ```

    **5. Choose a model.** Codex takes exact model ids, such as `gpt-6.2-sol`
    (adapter 2.9.0) or `gpt-5.6-sol`. `effort` is `low`, `medium` or `high`.
    Garuda sets the model, effort and mode only on adapter versions where that
    was proven: 2.9.0 and 2.1.1.

=== "OpenCode"

    **1. Install** OpenCode. Garuda launches `opencode acp`; there is no
    separate adapter.

    ```bash
    npm install -g opencode-ai
    opencode --version
    ```

    **2. Log in** to the provider account OpenCode should use.

    ```bash
    opencode auth login
    opencode auth list
    ```

    To log out later, run `opencode auth logout`.

    **3. Check that Garuda sees it.** The login shows as unknown here; the
    dashboard's **Connections** page can check it.

    ```bash
    garuda runtime inspect opencode
    ```

    **4. Define a role.** OpenCode's modes need `permissions: auto` (or
    `yolo`).

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: opencode
        permissions: auto
    ```

    **5. Choose a model** in OpenCode's own configuration (a `provider/model`
    name). Garuda cannot select one: a role with `model_id`, `effort` or
    `harness_mode` is refused with `role.options_unproven`.

=== "Cursor Agent"

    **1. Install** the Cursor Agent CLI by following Cursor's own
    instructions; the dashboard's **Connections** page shows the vendor's
    install command. Garuda launches `agent acp`, so check that the `agent`
    command works:

    ```bash
    agent --version
    ```

    **2. Log in** with your Cursor account.

    ```bash
    agent login
    ```

    To log out later, run `agent logout`.

    **3. Check that Garuda sees it.** The login shows as unknown here; the
    dashboard's **Connections** page can check it.

    ```bash
    garuda runtime inspect cursor
    ```

    **4. Define a role.** Garuda does not classify Cursor's permission modes
    yet, so the role runs only under `permissions: yolo`.

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: cursor
        permissions: yolo
    ```

    **5. Choose a model** in Cursor's own settings. `model_id`, `effort` and
    `harness_mode` are refused with `role.options_unproven`.

=== "Pi"

    **1. Install** Pi and the ACP adapter Garuda launches (`pi-acp`). You
    need both.

    ```bash
    npm install -g @earendil-works/pi-coding-agent
    npm install -g pi-acp
    pi-acp --version
    ```

    **2. Log in** inside Pi's own app. Run `pi` in a terminal, type `/login`
    and pick your subscription. To log out later, type `/logout` there.

    **3. Check that Garuda sees it.** The login shows as unknown.

    ```bash
    garuda runtime inspect pi
    ```

    **4. Define a role.** Pi's modes are not classified, so the role runs only
    under `permissions: yolo`.

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: pi
        permissions: yolo
    ```

    **5. Choose a model** in Pi's own settings. `model_id`, `effort` and
    `harness_mode` are refused with `role.options_unproven`.

=== "Goose"

    **1. Install** the Goose CLI by following Goose's own instructions; the
    dashboard's **Connections** page shows the vendor's install command.
    Garuda launches `goose acp`, so check that the `goose` command works:

    ```bash
    goose --version
    ```

    **2. Log in** from Goose's own setup screen: run this and choose
    **Configure Providers**.

    ```bash
    goose configure
    ```

    Goose has no log-out command. To stop using an account, run the same
    command and choose another provider.

    **3. Check that Garuda sees it.** The login shows as unknown.

    ```bash
    garuda runtime inspect goose
    ```

    **4. Define a role.** Goose's modes are not classified, so the role runs
    only under `permissions: yolo`.

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: goose
        permissions: yolo
    ```

    **5. Choose a model** in Goose's own settings. `model_id`, `effort` and
    `harness_mode` are refused with `role.options_unproven`.

=== "oh-my-pi (omp)"

    **1. Install** omp. Garuda launches `omp acp`, so check that the `omp`
    command works. This is a separate harness from Pi.

    ```bash
    npm install -g @oh-my-pi/pi-coding-agent
    omp --version
    ```

    **2. Log in.**

    ```bash
    omp login
    ```

    To log out later, run `omp auth-broker logout`.

    **3. Check that Garuda sees it.** The login shows as unknown.

    ```bash
    garuda runtime inspect omp
    ```

    **4. Define a role.** omp's modes are not classified, so the role runs
    only under `permissions: yolo`.

    ```yaml title="garuda.yaml"
    version: 1
    roles:
      coder:
        harness: omp
        permissions: yolo
    ```

    **5. Choose a model** in omp's own settings. `model_id`, `effort` and
    `harness_mode` are refused with `role.options_unproven`.

    !!! note "Checked without a prompt only"
        Only `omp/18.16.0` was checked, and only without sending a prompt:
        launch, handshake, a new session, cancel and shutdown. Prompted turns
        and permission requests are unverified. See the
        [conformance report](../development/omp-acp-conformance.md).

!!! warning "`permissions: yolo` approves everything"
    Cursor Agent, Pi, Goose and omp run only under `yolo`, which approves every
    request the harness makes. Use them in a checkout you can throw away, or
    prefer Claude Code and Codex, where Garuda can select a stricter mode.

### What each harness supports

**Id** is the value you write after `harness:` in a role.

| Harness | Id | Login check | Sets model, effort, mode | Lowest `permissions` |
|---|---|---|---|---|
| Claude Code | `claude` | Yes | Yes | `smart` |
| Codex | `codex` | Yes | Yes | `smart` |
| OpenCode | `opencode` | On request | No | `auto` |
| Cursor Agent | `cursor` | On request | No | `yolo` |
| Pi | `pi` | No | No | `yolo` |
| Goose | `goose` | No | No | `yolo` |
| oh-my-pi | `omp` | No | No | `yolo` |

- **Login check:** *Yes* means Garuda checks the login before a run: with
  `claude -p /usage` (it calls no model), then `claude auth status --json` when
  that shows no subscription login, and with `codex login status`. *On request*
  means only the dashboard's **Connections** page checks it, when you press
  **Check now** or log in or out there. Everywhere else, and for the other
  harnesses, the login shows as `unknown`.
- **Lowest `permissions`:** the lowest level the harness runs under. On
  Claude Code and Codex, `readonly` works too, but needs
  [Docker](roles.md#read-only-roles-run-in-docker).

### Check everything at once

After you write your roles, three commands check the whole setup. None of
them sends a prompt:

```bash
garuda runtime list
garuda doctor
garuda config check --probe
```

- `garuda runtime list` shows every harness Garuda knows: whether it is
  `available`, its version and its login state.
- `garuda doctor` checks the harnesses your roles use. Each line is
  `harness.ok` (logged in), `harness.logged_out`, `harness.cli_missing` or
  `harness.login_unknown`, with a fix.
- `garuda config check --probe` starts each harness once and confirms the
  model, effort and mode each role asks for:

```text title="What you should see"
[ok] coder: claude sonnet — claude 0.110.1 offers effort=high, mode=auto, model=sonnet
```

That line is for the `coder` role from the Claude Code tab above.

## Mix subscriptions in one flow

Each role names its own harness, so one flow can use several subscriptions.
Use this example when you have both Codex and Claude Code: Codex plans and
reviews, Claude Code builds.

```yaml title="garuda.yaml"
version: 1
roles:
  planner:
    harness: codex
    model_id: gpt-6.2-sol
    permissions: smart
    harness_mode: read-only    # asks before every edit, so it cannot edit in a flow
  coder:
    harness: claude
    model_id: sonnet
    permissions: auto          # an unattended step must be able to edit
    approvals:
      allow: ["python -m pytest*"]   # commands the coder may run without you
  reviewer:
    harness: codex
    model_id: gpt-6.2-sol      # another harness than the coder: the review is independent
    permissions: smart
    harness_mode: read-only
flows:
  codex-plans-claude-builds:
    description: Codex plans and reviews, Claude Code builds.
    limits: {silence_min: 30}  # stop a step whose harness is silent for 30 minutes
    steps:
      - {id: plan, role: planner, outputs: [plan]}
      - id: build
        role: coder
        inputs: [plan]
        outputs: [patch]
        review: {by: reviewer, max_rounds: 2}
      - {id: review, role: reviewer, inputs: [plan, patch], outputs: [review]}
```

```bash
garuda config check --probe
garuda flow run codex-plans-claude-builds -t "Add a /health endpoint that returns 200, with a test"
garuda flow show latest
```

```mermaid
flowchart LR
  plan["plan<br/>Codex · gpt-6.2-sol"] -- "plan" --> build["build<br/>Claude Code · sonnet"]
  build -- "patch" --> review["review<br/>Codex · gpt-6.2-sol"]
  review -- "changes requested<br/>(max 2 more rounds)" --> build
```

The roles can be assigned either way. The [home page](../index.md), the
[quickstart](../overview/quickstart.md) and the
[examples gallery](examples.md#two-subscriptions) show the reverse: Claude
Code plans and reviews, Codex builds. To swap the two, change only the
`harness` and `model_id` lines. The flow stays the same.

### Or let a lead hand out the work

In the flow above you fixed the steps. You can also list agents on your
subscriptions and let a **lead** agent decide who does what: a
[dynamic workflow](orchestrate.md). It uses more of your plan, about 3 to 10 times
one agent, and is off until you turn it on. To try it, follow
[Build a dynamic workflow](../use-cases/dynamic-workflow.md), or copy
[a team on mixed harnesses](examples.md#mixed-harness-team).

### Why the reviewer runs on a different model

A reviewer that is the same model as the coder tends to agree with it. Garuda
makes this a rule: a reviewer must differ from the role it reviews in
**harness or model**. If it does not, the flow stops before any session starts
with `flow.review_not_independent`.

| Coder | Reviewer | Result |
|---|---|---|
| `claude` · `sonnet` | `codex` · `gpt-6.2-sol` | Independent: another harness |
| `claude` · `sonnet` | `claude` · `opus` | Independent: another model on the same subscription |
| `claude` · `sonnet` | `claude` · `sonnet` | Refused: `flow.review_not_independent` |

The reviewer also must not be one of the coder's `fallback` entries or a role
the coder may consult. You can waive the rule with `independent: false` on the
review, and the flow is then labelled so. Details are in
[Review loops](defining-flows.md#review-loops).

!!! tip "One subscription is enough"
    With only Claude Code, give the coder `sonnet` and the reviewer `opus`.
    `garuda init --flows plan-build-review --model claude=sonnet --model claude=opus`
    writes exactly that.

## When a subscription hits its usage limit

A flow stops cleanly at the step that hit the limit. Finished steps are kept.

| What happened | What you see | What to do |
|---|---|---|
| A Claude Code step hit its limit | The flow pauses with `flow.quota_wait` and the reset time | After the reset, run `garuda flow resume latest` |
| The same, in a checked flow (`--check`) | `paused on a usage limit until …; resumes after the reset` | Nothing: the `flow run` process waits and continues |
| A Codex step hit its limit | `flow.step_failed` with a usage-limit cause | Run `garuda flow resume latest` once your quota is back |

Two ways to avoid waiting by hand:

- `garuda recovery enable` installs an hourly check that continues a paused
  flow after the reset. See
  [Automatic quota recovery](recovery.md#automatic-quota-recovery).
- A role's `fallback` list names another harness to use when the first one is
  logged out, missing or proved out of quota. It is tried once, before the run
  starts, never after a prompt was sent. See [Fallbacks](roles.md#fallbacks).

The full table is in [Recovery](recovery.md#usage-limits).

## What Garuda controls on an external harness

An external harness edits files and runs commands **with its own authority**.
Garuda decides who runs, with which model and mode, and records the result. It
does not sit between the harness and your files.

| Garuda does | Garuda does not |
|---|---|
| Set the model, effort and permission mode before the first prompt (Claude Code and Codex) | Apply its own permission rules or sandbox to the harness's tools |
| Refuse to start when the harness is logged out or its mode needs more than the role allows | Read, copy or store your vendor login |
| Answer the harness's approval requests: a flow step allows only commands in the role's `approvals.allow` and denies the rest | Limit turns, tokens or cost inside the harness (`--max-turns`, `--max-run-tokens` and `--max-run-cost-usd` are refused) |
| Compare the workspace before and after a read-only step, and stop the flow if it changed | Guarantee a harness's own "tests pass" claim: only your [checks](checked-flows.md) verify |
| Stop a step that is silent too long or past its deadline ([limits](long-running-steps.md)) | Choose a model on OpenCode, Cursor Agent, Pi, Goose or omp |
| Record every session, approval and changed file | |

Where to read more:

- Permission modes and what each needs:
  [A role's harness mode](roles.md#a-roles-harness-mode).
- Commands a step may run without you:
  [Commands a flow step may run without you](roles.md#commands-a-flow-step-may-run-without-you).
- Read-only roles (Docker, or a throwaway copy with
  `readonly_without_docker: copy`):
  [Read-only roles run in Docker](roles.md#read-only-roles-run-in-docker).
- The full comparison with the native harness:
  [Native and ACP behavior differ](../guides/external-harnesses.md#native-and-acp-behavior-differ).

## Questions

??? question "Do I need an API key?"
    No. Each harness uses the login you made with its own CLI. Only a role
    on the native harness (`harness: native`) calls a model directly, and it
    needs a provider API key or a local model.

??? question "Can Garuda see my login or my token?"
    No. Garuda runs the vendor's own command (for example
    `codex login status`) and keeps only the answer: logged in, logged
    out or unknown. It never reads a credential file and passes no API key
    variable to the harness.

??? question "Does a flow use up my plan?"
    Yes. Each step is a normal session on that harness and counts like any
    other use. `garuda init` prints the most sessions each flow can start, for
    example `flow plan-build-review: at most 7 invocations`.

??? question "I have one subscription. Can I still get an independent review?"
    Yes. Use two models of the same harness, for example `sonnet` for the
    coder and `opus` for the reviewer.

??? question "Why does my read-only role stop with `workspace.readonly_unenforced`?"
    A role with `permissions: readonly` or `write_policy: no-edits` on an
    external harness runs only in a Docker image you built. Without one, use
    the guardrail shape from this page (`permissions: smart` with
    `harness_mode: default` on Claude Code or `read-only` on Codex), or opt in
    to [the separated tier](roles.md#read-only-steps-without-docker-the-separated-tier).

??? question "The run stops with `role.model_unavailable`. What now?"
    The harness does not offer that exact model id on your plan. The message
    lists the models it does offer; put one of them in `model_id`.

??? question "Does this work on macOS?"
    Yes. Checked flows (`--check`) need Linux; on macOS run the flow without
    checks and run your tests yourself.

## Next steps

<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    Run a ready-made plan → build → review flow on the harness you just
    connected.

    [:octicons-arrow-right-24: Run it](first-flow.md)

-   :material-hammer-wrench: **Build your own workflow**

    ---

    Write your own roles and steps, one small change at a time.

    [:octicons-arrow-right-24: Build one](build-your-own.md)

-   :material-connection: **Connecting harnesses over ACP**

    ---

    The long version: adapter versions, limits, handoff and custom ACP
    servers.

    [:octicons-arrow-right-24: Full detail](../guides/external-harnesses.md)

-   :material-backup-restore: **Recovery**

    ---

    Usage limits, interruptions and crashes: what resumes and how.

    [:octicons-arrow-right-24: Recover](recovery.md)

</div>
