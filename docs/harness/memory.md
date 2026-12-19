# Memory notes

Let an agent propose notes about your project, and keep only the ones you accept.

An agent with notes turned on gets a `remember` tool. A proposal changes
nothing until you review it at a terminal; accepted notes load into later runs
of that agent as reviewed information, never as instructions.

## When to use it

The agent keeps rediscovering the same facts about your project ("tests run
with `python -m pytest -q`", "the staging config lives in `deploy/`"), and you
want it to keep them, but only the ones you approve.

## Quick example

<div class="gd-steps" markdown>

1.  **Turn notes on in an agent definition**

    ```yaml title=".agent/agents/mine.yaml"
    version: 1
    extends: garuda/build
    memory:
      notes: propose
    ```

2.  **Run the agent**

    ```bash
    garuda run --agent mine -t "Find out how to run this project's tests"
    ```

3.  **Review what it proposed**

    ```bash
    garuda memory list
    garuda memory review
    ```

    ```text title="What you should see"
    dc6c49fc  scope: project  session: 563025e0-…  state: pending
      This project's tests run with 'python -m pytest -q'.
    [a]ccept  [e]dit  [r]eject  [s]kip  [q]uit: a
      added to .agent/memory.md
    ```

    The next run of `mine` in this project starts with that note.

</div>

## How to use it

### Proposals

The agent calls `remember` with `text` and a `scope`:

| Scope | Accepted notes go to |
|---|---|
| `project` | `.agent/memory.md` in this project |
| `user` | `~/.agent/memory.md`, for all your projects |

- A proposal is at most 500 characters, and at most ten per task (shared
  with subagents). Anything that looks like a secret is refused and scrubbed
  from logs.
- A proposal may cite `sources` (workspace files) and `evidence`
  (references such as a session check):

```json
{"text": "Run make check for this project's tests.", "scope": "project", "sources": ["Makefile"], "evidence": ["session:563025e0#check"]}
```

  Each source must pass the run's permission rules as a `read_file` would; a
  refused source refuses the whole proposal (`memory.source_refused`). Garuda
  records each source's SHA-256 so the review shows exactly which version the
  note was based on.
- Optional `supersedes` lists accepted note ids the new note replaces, and
  `expires_at` an ISO timestamp with a timezone.
- Repeating the same text, scope and evidence within one task reuses the
  earlier decision.

### Review

| Command | What it does |
|---|---|
| `garuda memory list` | Pending proposals for this project (`--json` for scripts) |
| `garuda memory review` | Accept, edit or reject each one; needs a terminal |
| `garuda memory search QUERY` | Search accepted notes in this project |

Only a person at a terminal can accept. A headless run can propose but never
accept. Acceptance is recorded once, and refuses symlinks, another project's
proposals, and a proposal that changed after you saw it.

### Search accepted notes

```bash
garuda memory search "tests" --workspace . --max-chars 2000 --limit 5
```

The agent can search too, with
`{"action": "search", "query": "tests", "max_chars": 2000, "limit": 5}`.
Search uses word overlap, favours matches in the note text, and returns only
accepted notes from the current project (user-scope notes that originated
there included). Output defaults to 2,000 characters and five notes, at most
4,000 and ten.

Each result is labelled with its freshness:

| Label | Meaning |
|---|---|
| `current` | The cited files still match the recorded versions (not that the claim is true) |
| `stale` | A cited file changed or disappeared, the note expired or was superseded, or you deleted its line |
| `unknown` | No sources were recorded, or Garuda could not check them |

Notes sharing a cited file are labelled as possible conflicts.

### Remove a note

Delete its line (it carries a `garuda-note` marker) from `.agent/memory.md` or
`~/.agent/memory.md`. Search then reports the note as stale.

## Examples

### Keep notes in every project you work in

Use this when you want one personal agent that proposes notes wherever you
run it. Put the definition in your user agents directory. Project notes stay
with each project in `.agent/memory.md`; notes with scope `user` go to
`~/.agent/memory.md`.

```yaml title="~/.agent/agents/mine.yaml"
version: 1
extends: garuda/build
memory:
  notes: propose
```

```bash
garuda run --agent mine -t "Fix the failing test in tests/test_parser.py, and remember how this project runs its tests"
garuda memory review
```

### Check a note before you rely on it

Use this before a long task, to see which accepted notes the agent can find
on a topic and whether the files they cite have changed since.

```bash
garuda memory search "tests" --workspace . --limit 5
garuda agent prompt mine
```

A note labelled `stale` cites a file that changed: read it again, and delete
its line if it is no longer true. `garuda agent prompt` shows the notes that
load into the prompt, section by section.

## In a workflow

Memory notes belong to the native harness. A native role whose agent has
`memory.notes: propose` can propose notes in a flow step, and they wait for
your review like any other. An external harness keeps its own memory; an
agent definition cannot pass notes to it. See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! note "Which agents see notes"
    - Accepted notes load only for agents with `memory.notes: propose`. The
      packaged `build` agent does not set it.
    - Write `notes: "off"` with quotes when you mean off: a bare `off` is YAML
      `false`.

!!! note "What notes cannot hold"
    - Search does not index notes you wrote by hand without a marker, or
      session transcripts.
    - Notes share the instruction size cap (`memory.max_chars` per file).

## Next steps

<div class="grid cards" markdown>

-   :material-file-document-outline: **Project instructions**

    ---

    Standing rules for every run go in `AGENTS.md`, not in notes.

    [:octicons-arrow-right-24: Project instructions](project-instructions.md)

-   :material-robot: **Agent definitions**

    ---

    The `memory` fields of an agent, and the `remember` tool.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md#memory-notes)

-   :material-book-open-variant: **Tutorial: propose notes**

    ---

    Walk through a proposal, a review and a later run.

    [:octicons-arrow-right-24: Let the agent propose notes](../use-cases/customize.md#let-the-agent-propose-notes-to-remember)

</div>

More: [CLI reference: `garuda memory`](../reference/cli.md#garuda-memory-list) ·
[Configuration reference](../reference/configuration.md) ·
[Retrieve reviewed notes](../use-cases/customize.md#retrieve-reviewed-notes-with-source-evidence)
