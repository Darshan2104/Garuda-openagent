# Skills

Procedures the agent loads on demand. A skill is a `SKILL.md` file with a
name, a one-line description and step-by-step instructions. The agent's prompt
lists each skill in one line; the agent reads the full file only when the task
needs it. The format is compatible with Anthropic and OpenCode skills.

## When to use it

You have a repeatable procedure (writing release notes, cutting a release,
adding a migration) that is too long for `AGENTS.md` and only matters for some
tasks.

## Quick example

Create `.agent/skills/release-notes/SKILL.md`:

```markdown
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

```bash
garuda run -t "Write the release notes for the next version"
```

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

The packaged `build`, `plan` and `explore` agents are older-format profiles:
they see **project skills only**. A version 1 agent sees project, user and
packaged skills by default. To use your `~/.agent/skills/` everywhere, run your
own version 1 agent:

```yaml
# ~/.agent/agents/mine.yaml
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

## In a workflow

Skills belong to the native harness: a native role loads them like any native
run. An external harness (Claude Code, Codex) uses its own skills mechanism and
directories; a role's agent definition cannot pass skills to it (that refuses
with `agent.field_unsupported`). See [Workflows](../workflows/index.md).

## Limits and gotchas

- `allowed-tools` is advisory; use [permission rules](permissions.md) to
  enforce anything.
- Project skills are project text and grant nothing.
- A skill the agent never reads has no effect: make the description say when
  to use it.

## See also

- How it works: [How tools, skills and MCP servers are loaded](../how-it-works/tools-skills-mcp.md).
- [CLI reference: `garuda agent check`](../reference/cli.md#garuda-agent-check),
  [Configuration reference](../reference/configuration.md)
- Tutorial: [Add a skill](../use-cases/customize.md#add-a-skill)
- [Project instructions](project-instructions.md),
  [Agent definitions](agent-definitions.md#fields)
