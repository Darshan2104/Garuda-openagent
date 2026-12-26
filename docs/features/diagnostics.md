# Diagnostics

Find out why a run or flow will not start, before you spend a prompt on it.

Three commands tell you whether Garuda is set up correctly before a run fails:

- `garuda doctor` checks your settings, `garuda.yaml`, the harnesses your roles
  use, leases and worktrees. Every line has a stable code and a fix.
- `garuda config show` prints the effective `garuda.yaml` and where each value
  came from.
- `garuda config check` checks each role's model, effort and permission mode
  against what its harness offers.

None of them runs a task or sends a prompt.

## When to use it

- Right after installing Garuda or writing a `garuda.yaml`.
- When a run or flow is refused before it starts (exit `2`).
- In CI, as a first step that fails fast on a broken setup.

## Quick example

```bash
garuda doctor
garuda config show
garuda config check --probe
```

On a machine with no `garuda.yaml` yet, `garuda doctor` prints this (shortened;
one `harness.not_checked` line appears per known harness):

```text title="What you should see"
· config.missing: no garuda.yaml (/home/me/.agent/garuda.yaml)
    fix: Create one with `garuda init`.
· harness.not_checked: claude: not used by your roles
    fix: Check it with `garuda doctor --runtime claude`.
· harness.not_checked: codex: not used by your roles
    fix: Check it with `garuda doctor --runtime codex`.
· notify.off: notify: not configured (flows notify nobody)
    fix: Optional: add `notify` to your global settings.yaml to be told when a flow stops or waits.
```

Every line is a code, a message and a fix. `·` is information, `!` a warning,
`✗` an error. Here nothing is wrong: there is only nothing configured yet, and
`garuda config show` and `garuda config check` say
``No garuda.yaml (user or project). `garuda init` proposes one.``

## Example: a flow is refused before its first step

Use this order when `garuda flow run` exits `2` with `Error: CODE: message`.

<div class="gd-steps" markdown>

1.  **Check the setup**

    ```bash
    garuda doctor
    ```

    Look for `✗` lines. `harness.logged_out` means log in with that harness's
    own CLI; `harness.cli_missing` means install it or change the role.

2.  **Check each role against its harness**

    ```bash
    garuda config check --probe
    ```

    One line per role says whether its model and effort can be set. `--probe`
    starts each host harness once, without a prompt, and asks what it offers.

3.  **Read the effective configuration**

    ```bash
    garuda config show
    garuda flow list
    ```

    `config show` prints where each value came from. `flow list` names any
    role a flow needs that is not defined.

4.  **Look the code up**

    Every refusal and stop code has a row with its fix in
    [Troubleshooting](../reference/troubleshooting.md).

</div>

## `garuda doctor`

```bash
garuda doctor --json
garuda doctor --runtime codex
```

| Flag | Use |
|---|---|
| `--workspace DIR` | Project to check (default `.`) |
| `--runtime ID` | Also check this harness. By default only the harnesses your roles use (fallbacks included) are probed |
| `--json` | Print a JSON list |
| `--recover-project-ids` | Rebuild session project ids after the project key was lost |

Each finding has a `code`, a `level` (`info`, `warning` or `error`), a
`message` and a `fix`. Text output marks them `·`, `!` and `✗`:

```json
[
  {"code": "harness.logged_out", "level": "error",
   "message": "…", "fix": "…"}
]
```

Doctor exits `1` when any finding is an error, else `0`. It also validates the
global `~/.agent/settings.yaml` (capacity, routing, models, bindings,
collection, hooks, runtimes and more) and reports problems there as
`settings.invalid` with the key and a hint. It never runs configured hooks. A
login check that timed out is reported as such, never as "logged out".

Doctor also reports optional flow helpers. The first two are information only:

| Code | Meaning |
|---|---|
| `notify.off`, `notify.configured` | Whether you have set up [notifications](../workflows/run-watch-resume.md#get-told-when-a-flow-stops-or-waits) for a flow that stops or waits. `garuda notify test` sends a test event |
| `keep_awake.available`, `keep_awake.unavailable` | Whether a sleep inhibitor was found and whether [`flows.keep_awake`](../workflows/run-watch-resume.md#keep-the-machine-awake) is on |
| `triggers.off`, `triggers.ok` | Whether [triggers](triggers.md) are on, and when their timer last ran |
| `triggers.timer_broken`, `triggers.tick_stale`, `triggers.tick_problem` | Triggers are on, but the timer is not installed as it should be (an error), has not run for ten minutes, or its last look had a problem |
| `triggers.attention` | A trigger paused itself, its record cannot be read, or it cannot be told how its last run ended |
| `triggers.project_file` | This project's `settings.yaml` has a `triggers` block; it is not used (an error) |

## `garuda config show`

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--flow NAME` | Print one flow (packaged or yours), ready to copy into your file |
| `--json` | `config`, `provenance` (key to source file) and `withheld` (project keys left out until you trust them) |

`config` is `null` when there is no `garuda.yaml`. Project values that need
trust appear under `withheld` until you run `garuda config trust` in a terminal.

## `garuda config check`

| Flag | Use |
|---|---|
| `--workspace DIR` | Project (default `.`) |
| `--probe` | Start each external harness once, without a prompt, and check that it offers the role's model and effort |
| `--json` | Print one JSON document |

It exits `1` when a role has an error and `2` when the configuration cannot be
loaded.

Each role prints one line with a status (`ok`, `warning`, `error` or
`not-checked`):

```text title="What you should see"
[not-checked] claude-coder: claude sonnet — settable on a proven adapter; run with --probe to check what the installed harness offers
[not-checked] claude-planner: claude sonnet — read-only: runs in its Docker confinement image, which is not probed
```

For a read-only role on an external harness the line says where it runs: in its Docker
image, in a [copy without Docker](../workflows/roles.md#read-only-steps-without-docker-the-separated-tier),
or that it is refused when it runs because neither is set up.

### Design advice

After the role lines, `garuda config check` reads every flow in your
`garuda.yaml` files and prints `[advice]` lines about a flow that is valid but
weak, for example an editing step that nothing reviews or checks, or an
external harness step with no silence limit or deadline:

```text
[advice] flow f, step build: external role coder runs here with no silence limit or deadline; ... Fix: add limits: {silence_min: 30} ... (advice.no_silence_limit)
```

Advice never changes the exit code and never refuses a flow. With `--json`
each item is a row with `"status": "advice"` and a `code`. The full list of
advice codes is in
[Defining flows: design advice](../workflows/defining-flows.md#design-advice).

## Other inspection commands

| Command | Shows |
|---|---|
| `garuda runtime list` | Every runtime, installed or not, with version, login and limit state |
| `garuda agent check NAME` | Mistakes in an agent definition (exit `1` on error) |
| `garuda agent show NAME` | Every effective setting of an agent |
| `garuda mcp list` | Resolved MCP servers and their tools |
| `garuda lsp list` | Configured language servers (starts nothing) |
| `garuda flow list` | Flows you can run, with any roles that are not defined |
| `garuda --version` | The installed version, plus the git commit from a checkout |

## Common first-run failures

| Symptom | Likely cause and fix |
|---|---|
| `garuda: command not found` | The virtual environment is not active. Activate it or add its `bin` to `PATH` |
| Missing credential or provider authentication error | The native harness needs an API key for the selected model (the default model uses `OPENROUTER_API_KEY`). A Claude Code or Codex login is not an API key: run those through a role or `--runtime` |
| `harness.cli_missing` | The harness a role uses is not installed. Install it, or change the role |
| `harness.logged_out` | Log in with the harness's own CLI (for Codex, `codex login`), then run again |
| `config.invalid` | A bad value in `garuda.yaml`; the message names its path |
| `config.project_untrusted` | The project's `garuda.yaml` has checks or models you have not trusted. Review them with `garuda config trust` |
| `config.conflict` with a pointer to `garuda config migrate` | A `settings.yaml` key such as `routing` or `models` was put in `garuda.yaml` |
| `workspace.missing`, `workspace.not_directory` | `--workspace` points at a path that does not exist or is a file |
| `flow.unknown` | No flow by that name; `garuda flow list` shows the names |
| Python version error | Garuda needs Python 3.12 or newer |

Every error and stop code, with its fix, is in
[Troubleshooting](../reference/troubleshooting.md).

## When asking for help

`garuda runtime support --session latest` prints a redacted support bundle for
one session: failure causes, identities and versions, never credentials,
prompts or transcripts. Add `--select causes,identities --preview` to see
exactly what would be shared.

!!! note "What a bundle never holds"
    Credentials, prompts and transcripts are left out. Read the preview before
    you send a bundle to anyone.

## Next steps

<div class="grid cards" markdown>

-   :material-lifebuoy: **Troubleshooting**

    ---

    Every error and stop code, with its cause and fix.

    [:octicons-arrow-right-24: Look up a code](../reference/troubleshooting.md)

-   :material-gauge: **Usage, cost and limits**

    ---

    Provider logins, limit readings and what runs cost.

    [:octicons-arrow-right-24: Usage and limits](usage-and-limits.md)

-   :material-file-cog-outline: **Configuration reference**

    ---

    Every `garuda.yaml` key and what it accepts.

    [:octicons-arrow-right-24: Configuration](../reference/configuration.md)

-   :material-console: **Setup commands**

    ---

    `garuda init`, `doctor`, `config` and their flags.

    [:octicons-arrow-right-24: CLI reference](../reference/cli.md#configuration-and-setup)

</div>
