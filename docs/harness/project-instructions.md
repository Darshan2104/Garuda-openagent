# Project instructions (AGENTS.md)

Write your project's rules once in `AGENTS.md`, and every native run in that project reads them.

Text in `AGENTS.md` (or `GARUDA.md`) at the project root is added to the
agent's instructions on every native run in that workspace.

## Before you start

- Garuda installed, and a model the native harness can call
  ([Before you start](index.md#before-you-start)).
- A project directory you can add a file to.

## When to use it

You keep repeating the same guidance: "run tests with `make test`", "never
touch `migrations/`", "the API lives in `src/api/`".

## Quick example

<div class="gd-steps" markdown>

1.  **Write the file**

    Save this as `AGENTS.md` at the project root:

    ```markdown title="AGENTS.md"
    # Notes for coding agents

    - Run the tests with `make test`. Never run `make deploy`.
    - The API is in `src/api/`; the background worker is in `src/worker/`.
    - Keep functions under 50 lines and add a test for every bug fix.
    ```

2.  **Check what the agent sees**

    ```bash
    garuda agent prompt build
    ```

    The command prints the prompt of the `build` agent section by section.
    Your file is one of the sections.

3.  **Run a task as usual**

    ```bash
    garuda run -t "Fix the failing test in tests/test_parser.py"
    ```

    No flag is needed: the file loads on every native run in this workspace.

</div>

## How to use it

### Which files load

| File | Loaded by | Setting |
|---|---|---|
| `AGENTS.md`, then `GARUDA.md`, at the workspace root | Every agent | `memory.project` (default `[AGENTS.md, GARUDA.md]`; `[]` turns it off) and `memory.project_mode`: `first` (default: only the first file found) or `all` |
| `~/.agent/AGENTS.md` (your own instructions) | Version 1 agents by default | `memory.user` (`false` to skip) |
| `.agent/memory.md`, `~/.agent/memory.md` | Agents with `memory.notes: propose` | Notes you accepted ([Memory notes](memory.md)) |
| `.context/architecture.md`, `decisions.md`, `discoveries.md`, `conventions.md` | Agents with `memory.context_pack: true` | `memory.context_pack` |

The packaged agents (`build`, `plan`, `explore`) are older-format profiles and
do not load `~/.agent/AGENTS.md`. To get it, run your own version 1 agent that
extends one of them:

```yaml title="~/.agent/agents/mine.yaml"
version: 1
extends: garuda/build
```

```bash
garuda run --agent mine -t "Fix the failing test in tests/test_parser.py"
```

Only root files load. Nested `AGENTS.md` files in subdirectories, and
`CLAUDE.md`, are not loaded unless you list them in `memory.project`. A
symlink such as `AGENTS.md -> CLAUDE.md` that stays inside the project is
followed.

### Size limits

- Each file is cut at `memory.max_chars` (default 8,000 characters). Garuda
  says so: the section ends with a note, a `memory.truncated` warning is
  printed, and the `session_start` event lists it.
- The whole instruction text is capped at `memory.max_total_chars` (default
  32,000). When it is too big, the context pack is trimmed first, then
  project files. The agent's own instructions are never cut; if they don't fit,
  the agent is refused.

### What goes into the prompt, in order

1. the agent's own instructions;
2. `~/.agent/AGENTS.md`;
3. the skills index ([Skills](skills.md));
4. project instruction files, then accepted notes;
5. the context pack.

`garuda agent prompt NAME` prints the result section by section, with sizes,
an estimated token count and a digest. Each run records the digest of the
prompt it sent. On `--resume`, the current instructions replace the ones the
earlier session started with.

### Inspect every instruction source

```bash
garuda agent show garuda/build --workspace . --instruction-sources --json
```

This inventories `AGENTS.md`, `GARUDA.md` and `CLAUDE.md`, nested copies
included, without loading anything new. Each source reports its path, whether
it loaded, which file it shadows or duplicates, and possible conflicts between
files with different text. Foreign hooks, tools, MCP servers and permissions
in those files are never imported; front matter grants nothing.

### What a repository can and cannot do

A cloned repository can ship `AGENTS.md`, agents, skills, MCP configuration
and settings under `.agent/`. It cannot authorize anything that runs its own
code:

| A project file can | Only your global settings can |
|---|---|
| Add instructions, agents and skills | Load Python tools from `.agent/tools/` (`load_project_tools: true`) |
| Propose MCP servers | Run project hooks and reminders (`trust_project_hooks: true`) |
| Pick a model binding you defined | Define models, endpoints and bindings |
| Set a permission mode up to your ceiling | Raise that ceiling (`agents.project_ceiling`) |
| — | Turn on the browser tool or language servers |

A project's MCP servers start only after `garuda mcp trust`
([MCP servers](mcp.md)).

!!! warning "Read a cloned repository's files before you run in it"
    Before running Garuda in someone else's repository, read its `AGENTS.md`,
    `.agent/agents/`, `.agent/mcp.json`, `.agent/settings.yaml` and
    `garuda.yaml`: a project agent can replace a packaged one by name, and
    instructions can ask for anything.

Instructions are guidance, not enforcement. Use
[permission rules](permissions.md) for anything that must not happen.

## Examples

### Keep the agent out of a directory

Use this when one directory must never change, such as generated database
migrations. Say so in `AGENTS.md`, and back it with a permission rule, because
instructions alone are only guidance.

```markdown title="AGENTS.md"
# Notes for coding agents

- Never edit anything under `migrations/`. Ask a person to generate migrations.
- Run the tests with `make test` before you finish.
```

```yaml title=".agent/agents/careful.yaml"
version: 1
extends: garuda/build
permissions:
  mode: smart
  rules:
    paths:
      deny: ["migrations/**"]   # never read or write these
```

```bash
garuda agent check careful
garuda run --agent careful -t "Add a created_at field to the Order model"
```

A `deny` path rule covers reads as well as writes. See
[Permissions](permissions.md#rules).

### Load CLAUDE.md as well as AGENTS.md

Use this when the project already keeps its rules in `CLAUDE.md` for another
coding agent and you want the native harness to read both files.

```yaml title=".agent/agents/both-files.yaml"
version: 1
extends: garuda/build
memory:
  project: [AGENTS.md, CLAUDE.md]
  project_mode: all        # load every listed file, not only the first found
```

```bash
garuda agent prompt both-files
garuda run --agent both-files -t "Explain how this project is organized"
```

## In a workflow

A native role loads the project's instruction files like any native run. An
external harness (Claude Code, Codex) reads its own instruction files, such as
`CLAUDE.md` or `AGENTS.md`, by its own rules; Garuda does not inject these
sections into it. A role's agent can pass added instructions to an external
harness as a labelled block in the first message. See
[Workflows](../workflows/index.md).

## Limits and gotchas

!!! note "Keep the file short"
    Text past `memory.max_chars` is silently useless to the agent; keep the
    file short and move procedures into [skills](skills.md).

!!! note "Only the first file loads by default"
    `GARUDA.md` is ignored when `AGENTS.md` exists, unless `project_mode: all`.

## Next steps

<div class="grid cards" markdown>

-   :material-robot: **Agent definitions**

    ---

    Bundle instructions, tools and permissions into your own agent.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md#what-goes-into-the-prompt)

-   :material-book-open-variant: **Skills**

    ---

    Move long procedures out of `AGENTS.md` into files read on demand.

    [:octicons-arrow-right-24: Skills](skills.md)

-   :material-brain: **Memory notes**

    ---

    Let the agent propose facts to keep, and accept the ones you want.

    [:octicons-arrow-right-24: Memory notes](memory.md)

-   :material-shield-check: **Permissions**

    ---

    Enforce what instructions can only ask for.

    [:octicons-arrow-right-24: Permissions](permissions.md)

</div>

More: [CLI reference: `garuda agent prompt`](../reference/cli.md#garuda-agent-prompt) ·
[Configuration reference](../reference/configuration.md) ·
Tutorial: [Give Garuda project instructions](../use-cases/customize.md#give-garuda-project-instructions)
