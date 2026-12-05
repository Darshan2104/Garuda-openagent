# Single agent on Claude Code

One role, `coder`, on Claude Code with the `haiku` model. It is the default
role, so a plain `garuda run -t "..."` uses your Claude subscription login and
needs no API key. This is the smallest useful `garuda.yaml`.

## Prerequisites

- Garuda installed ([Quickstart](../../docs/guides/getting-started.md)).
- Node.js 22+, Claude Code logged in, and the `claude-agent-acp` adapter
  ([Vendor setup](../../docs/guides/external-harnesses.md#vendor-setup)).
- A Git checkout to ask about. The commands below create a small sample one.

## Set up

This `garuda.yaml` is a *user* file: Garuda reads it from `~/.agent/garuda.yaml`.
If you already have one, copy the `roles` entry into it instead.

```bash
mkdir -p ~/.agent
cp -n examples/single-agent-claude/garuda.yaml ~/.agent/garuda.yaml
garuda runtime inspect claude     # expect "claude: logged in"
garuda config check --probe       # expect "[ok] coder: claude haiku ..."
garuda starter example reconnect ~/garuda-reconnect
cd ~/garuda-reconnect
```

`cp -n` never overwrites an existing file. `config check --probe` starts the
harness once, without a prompt, to confirm it offers `haiku` and `effort: low`.

## Run

```bash
garuda run -t "Summarize this repository in three short bullet points. Do not edit any file."
garuda sessions
garuda sessions show latest
garuda run --resume latest -t "Which file holds the tests? Answer in one line."
```

`--role coder` is implied by `defaults.role`. Pass `--role NAME` to use another
role, or `--runtime native` to use Garuda's own loop (which needs an API key).

## Expected output

From a real run (your text will differ):

```text
[garuda] role coder: claude (haiku · low)
[lifecycle] started
[usage] context 25323/1000000, model claude-haiku-5-5
[tool] Terminal (execute, pending)
[tool] Terminal completed
...
- **What it is:** A small synchronous retry client (`client.py`) ...
- **Tests:** `test_client.py` is a pytest suite that pins the retry contract ...
- **Pending work:** `AGENTS.md` asks for observable status ...
[usage] context 26847/1000000, cost $0.0040, model claude-haiku-5-5
[lifecycle] completed end_turn
session 0f70b271-...: completed (turn 1, 88 normalized events; the ACP result is not verified by Garuda)
```

The exit status is `0`. `garuda sessions` lists the run as `completed`, and
`sessions show latest` prints its record. "Not verified" means no check ran:
add `--check "python -m pytest -q"` to have Garuda run your tests after the
session and record the result as its verification.

## Notes

- `permissions: smart` lets Claude Code edit files in the workspace (its
  `acceptEdits` mode) and asks you before anything else. A run with no terminal
  to ask denies those requests.
- `--resume latest` on a harness starts a new, linked session from a brief of
  the earlier one; see
  [Resume after an interruption](../../docs/guides/sessions-and-flows.md#resume-after-an-interruption-or-usage-limit).
- Next: a [plan, build and review flow](../plan-build-review/README.md).
