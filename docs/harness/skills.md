# Skills

Give the agent step-by-step procedures that it reads only when a task needs them.

A skill is a `SKILL.md` file with a name, a one-line description and
step-by-step instructions. The agent's prompt lists each skill in one line;
the agent reads the full file only when the task needs it. The format is
compatible with Anthropic and OpenCode skills.

## Before you start

- Garuda installed, and a model the native harness can call
  ([Before you start](index.md#before-you-start)).
- A project directory. Project skills live in `.agent/skills/`.

## When to use it

You have a repeatable procedure (writing release notes, cutting a release,
adding a migration) that is too long for `AGENTS.md` and only matters for some
tasks.

## Quick example

<div class="gd-steps" markdown>

1.  **Write the skill**

    Create `.agent/skills/release-notes/SKILL.md`:

    ```markdown title=".agent/skills/release-notes/SKILL.md"
    ---
    name: release-notes
    description: Write release notes from the commits since the last tag
    allowed-tools: bash, read_file, write_file
    ---

    1. Find the last tag with `git describe --tags --abbrev=0`.
    2. List the commits since it with `git log <tag>..HEAD --oneline`.
    3. Group them under Added, Changed, and Fixed.
    4. Write the result to RELEASE_NOTES.md.
    ```

2.  **Check that the agent lists it**

    ```bash
    garuda agent prompt build
    ```

    Look for the "Available skills" section. It has one line for
    `release-notes`:

    ```text title="What you should see"
    ## Available skills
    - release-notes (.agent/skills/release-notes/SKILL.md) [tools: bash, read_file, write_file]: Write release notes from the commits since the last tag
    ```

3.  **Ask for the job**

    ```bash
    garuda run -t "Write the release notes for the next version"
    ```

    The agent reads the skill file, then follows its steps.

</div>

## How to use it

### The file

| Front matter | Meaning |
|---|---|
| `name` | The skill's name (default: its directory name) |
| `description` | One line shown in the index; write it so the agent knows when to use the skill |
| `allowed-tools` | Optional list of tools; advice to the model, not enforcement |

Garuda looks for `SKILL.md` (or `skill.md`) in each skills directory and its
subdirectories. Each file is read once, bounded (256 KiB), without following a
symlink, and must stay inside its directory.

### Where skills come from

| Source | Directory |
|---|---|
| project | `.agent/skills/` (and `.garuda/skills/`), plus any `skills.dirs` the agent names |
| user | `~/.agent/skills/` (next to your global settings) |
| packaged | Skills shipped with Garuda (none ship today) |

When two sources define the same name, the nearer one wins (project, then
user, then packaged) and the others are recorded as shadowed.

Garuda also has one optional skill, `garuda-flows`, that teaches an agent to write
flows. It is not loaded unless you install it: `garuda flow skill --install garuda`
adds it to your user skills ([Describe a flow](../workflows/describe-a-flow.md)).

The packaged `build`, `plan` and `explore` agents are older-format profiles:
they see **project skills only**. A version 1 agent sees project, user and
packaged skills by default. To use your `~/.agent/skills/` everywhere, run your
own version 1 agent:

```yaml title="~/.agent/agents/mine.yaml"
version: 1
extends: garuda/build
```

### Choose which skills an agent sees

```yaml
skills:
  from: [project]            # sources: project, user, packaged
  include: [release-notes]   # only these (omit for all; [] for none)
  exclude: [old-procedure]
  dirs: [tools/skills]       # extra project directories, relative to the workspace
  load: index                # index (default): names only, read on demand; full: every body in the prompt
```

`load: full` puts every skill body into the prompt, which costs context on
every turn; keep `index` unless you have one or two short skills.

### What the agent sees

With `load: index`, the prompt gets an "Available skills" section with one
line per skill: its name, file path, description and any `[tools: …]`, and an
instruction to read the file with `read_file` before using it and to keep to
the listed tools while doing so. `garuda agent prompt NAME` shows the section.

### Check an agent against its skills

```bash
garuda agent check mine
```

`garuda agent check` reports `skill.tool_not_granted` when a skill lists a tool
the agent does not have.

A skill file whose front matter Garuda cannot read is skipped: invalid YAML
(most often an unquoted `: ` inside `description:`), front matter that is not
a list of `key: value` fields, or a `name` that is not text. A run logs a
warning naming the file, the other skills still load, and `garuda agent check`
reports `skill.invalid_frontmatter` with the path. Quote such a value:
`description: "Use when: the user asks for PDFs"`.

## Examples

### A skill for adding a database migration

Use this when a task has steps people forget, such as generating a migration
and checking that it can be undone. The description says when the skill
applies, so the agent picks it up from a plain request.

```markdown title=".agent/skills/add-migration/SKILL.md"
---
name: add-migration
description: "Use when a model or table changes: create and test a database migration"
allowed-tools: bash, read_file, edit
---

1. Change the model in `src/models/`.
2. Generate the migration with `make migration NAME=<short_name>`.
3. Read the generated file and remove anything unrelated to the change.
4. Run `make migrate` and then `make migrate-down` to check that it can be undone.
5. Run the tests with `make test`.
```

```bash
garuda run -t "Add a created_at column to the orders table"
```

The description holds a `: `, so it is quoted. The `make` targets are this
project's own; write the commands your project uses.

### One agent that sees your personal skills only

Use this when you keep your own procedures in `~/.agent/skills/` and want an
agent that ignores whatever a repository ships.

```yaml title="~/.agent/agents/my-skills.yaml"
version: 1
extends: garuda/build
skills:
  from: [user]
```

```bash
garuda agent check my-skills
garuda run --agent my-skills -t "Write the release notes for the next version"
```

## In a workflow

Skills belong to the native harness: a native role loads them like any native
run. An external harness (Claude Code, Codex) uses its own skills mechanism and
directories; a role's agent definition cannot pass skills to it (that refuses
with `agent.field_unsupported`). See [Workflows](../workflows/index.md).

## Limits and gotchas

!!! warning "`allowed-tools` enforces nothing"
    `allowed-tools` is advisory; use [permission rules](permissions.md) to
    enforce anything. Project skills are project text and grant nothing.

!!! note "A skill the agent never reads has no effect"
    Make the description say when to use it.

## Next steps

<div class="grid cards" markdown>

-   :material-file-document-outline: **Project instructions**

    ---

    Short rules that every run should read, in `AGENTS.md`.

    [:octicons-arrow-right-24: Project instructions](project-instructions.md)

-   :material-robot: **Agent definitions**

    ---

    Choose which skills, tools and permissions one agent gets.

    [:octicons-arrow-right-24: Agent definitions](agent-definitions.md#fields)

-   :material-server-network: **MCP servers**

    ---

    Add tools from another system, such as an issue tracker.

    [:octicons-arrow-right-24: MCP servers](mcp.md)

</div>

More: How it works: [How tools, skills and MCP servers are loaded](../how-it-works/tools-skills-mcp.md) ·
[CLI reference: `garuda agent check`](../reference/cli.md#garuda-agent-check) ·
[Configuration reference](../reference/configuration.md) ·
Tutorial: [Add a skill](../use-cases/customize.md#add-a-skill)
