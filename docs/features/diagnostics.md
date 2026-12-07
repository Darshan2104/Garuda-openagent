# Diagnostics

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
| Missing credential or provider authentication error | The native loop needs an API key for the selected model (the default model uses `OPENROUTER_API_KEY`). A Claude Code or Codex login is not an API key: run those through a role or `--runtime` |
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

## See also

- [Troubleshooting](../reference/troubleshooting.md).
- [Usage, cost and limits](usage-and-limits.md): provider login and limit readings.
- [CLI reference: configuration and setup](../reference/cli.md#configuration-and-setup).
- [Configuration reference](../reference/configuration.md).
