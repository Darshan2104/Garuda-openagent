# Level 3 · Teach it your project

<span class="gd-level">Level 3</span> Add files to your repository so every run knows your conventions, uses the right tools, and follows your rules.

**After this level you can:**

- give standing instructions in `AGENTS.md` and write your own agent;
- see exactly which settings and prompt an agent will run with;
- add skills, reviewed memory notes, MCP servers and a language server;
- block or log tool calls with a hook, and add your own Python tools.

## Before you start

- Garuda is installed and has a model for the native harness (see
  [Models](../harness/models.md)). The `garuda agent`, `garuda memory`,
  `garuda mcp` and `garuda lsp` commands need no model.
- A project directory. The files on this page live in it, or in `~/.agent/`
  for all your projects:

```text title="Where the files go"
your-project/
├── AGENTS.md              # standing instructions (or GARUDA.md)
├── garuda.yaml            # checks and flows for this project (see Level 5)
└── .agent/                # .garuda/ also works
    ├── agents/            # your own agents: <name>.yaml or <name>.md
    ├── skills/            # <name>/SKILL.md procedures
    ├── tools/             # Python tools (opt-in, runs repo code)
    ├── memory.md          # notes you accepted with `garuda memory review`
    ├── mcp.json           # MCP servers (start only after `garuda mcp trust`)
    └── settings.yaml      # project defaults
```

!!! warning "Cloned repositories can ship these files too"
    Before running Garuda in someone else's repository, read its `AGENTS.md`,
    `.agent/agents/`, `.agent/mcp.json`, `.agent/settings.yaml`, and
    `garuda.yaml`. A project agent can replace a built-in one, and project
    settings can turn on the collection model. The project's MCP servers and
    `garuda.yaml` checks don't run until you trust them, and Python tools and
    hooks never run unless **you** opt in.

!!! note "Most of this shapes Garuda's native harness"
    Project instructions, skills, memory notes, MCP servers, hooks, reminders,
    language servers, output schemas and Python tools are read by Garuda's
    native agent loop, which needs a provider API key to run. The `garuda
    agent`, `garuda memory`, `garuda mcp` and `garuda lsp` commands on this page
    inspect and edit those files without calling a model. An external harness
    (Claude Code, Codex) keeps its own prompt, skills, memory and tools: an
    agent on such a role passes on only its effort, permission mode and added
    instructions, and any other field is refused by name
    (`agent.field_unsupported`). See
    [Agents on roles and external harnesses](../harness/agent-definitions.md#agents-on-roles-and-external-harnesses).

## Recipes on this page

| Recipe | Use it when | Command or file |
|---|---|---|
| [Give Garuda project instructions](#give-garuda-project-instructions) | You keep repeating the same guidance | `AGENTS.md` at the project root |
| [Create your own agent](#create-your-own-agent) | A job needs its own instructions, tools, rules or limits | `garuda agent new docs-writer --from garuda/build --project` |
| [See exactly what an agent will do](#see-exactly-what-an-agent-will-do) | You want to know an agent's real settings before running it | `garuda agent show docs-writer` |
| [Inspect foreign instruction sources](#inspect-foreign-instruction-sources) | The repository has `AGENTS.md`, `GARUDA.md` and `CLAUDE.md` files | `garuda agent show garuda/build --workspace . --instruction-sources --json` |
| [Get structured JSON back](#get-structured-json-back) | A program, not a person, reads the result | `output.schema` in the agent |
| [Let the agent propose notes to remember](#let-the-agent-propose-notes-to-remember) | The agent keeps rediscovering the same facts | `garuda memory review` |
| [Retrieve reviewed notes with source evidence](#retrieve-reviewed-notes-with-source-evidence) | You want accepted notes back, with their freshness | `garuda memory search "tests" --workspace .` |
| [Add a skill](#add-a-skill) | You have a repeatable procedure | `.agent/skills/<name>/SKILL.md` |
| [Connect MCP tools](#connect-mcp-tools) | The agent needs tools from another system | `.agent/mcp.json`, then `garuda mcp trust` |
| [Read MCP resources and prompts](#read-mcp-resources-and-prompts) | An MCP server offers documentation or reusable prompts | `context_access` in `~/.agent/mcp.json` |
| [Navigate code with a language server](#navigate-code-with-a-language-server) | Text search keeps finding the wrong thing | `garuda lsp list` |
| [Preview and apply a semantic refactor](#preview-and-apply-a-semantic-refactor) | You rename a symbol across the workspace | the `lsp` and `lsp_apply` tools |
| [Block or log tool calls with a hook](#block-or-log-tool-calls-with-a-hook) | A rule is easier to write as a script | `hooks:` in `~/.agent/settings.yaml` |
| [Remind the agent after relevant tool calls](#remind-the-agent-after-relevant-tool-calls) | The agent should get a note after certain tool calls | `reminders:` in `~/.agent/settings.yaml` |
| [Add your own Python tools](#add-your-own-python-tools) | No built-in or MCP tool does what you need | `garuda run --load-project-tools -t "…"` |

## Give Garuda project instructions

<p class="gd-facts">Applies to: every run in this project</p>

**Use it when** you keep repeating the same guidance ("run tests with
`make test`", "never touch `migrations/`").

Create `AGENTS.md` (or `GARUDA.md`) at the project root:

```markdown title="AGENTS.md"
# Notes for coding agents

- Run the tests with `make test`. Never run `make deploy`.
- The API is in `src/api/`; the background worker is in `src/worker/`.
- Keep functions under 50 lines and add a test for every bug fix.
```

**What happens**

- Garuda adds the first 8,000 characters of the file to the agent's
  instructions on every run in that workspace.

**Watch for**

- A longer file is cut at that point, and Garuda says so: the prompt ends the
  section with a note, a `memory.truncated` warning is printed, and the
  `session_start` event lists the diagnostic.

## Create your own agent

<p class="gd-facts">Applies to: runs with <code>--agent &lt;name&gt;</code> · Format: version 1 agent definition</p>

**Use it when** a job needs its own instructions, tools, rules, or limits.

Start from a packaged agent and change only what you need:

```bash
garuda agent new docs-writer --from garuda/build --project
```

That writes `.agent/agents/docs-writer.yaml` (drop `--project` to write it to
`~/.agent/agents/` for all your projects). Edit it:

```yaml title=".agent/agents/docs-writer.yaml"
version: 1
extends: garuda/build
description: Edits Markdown documentation
instructions:
  text: |
    You are the technical writer for this project.
    Edit only Markdown files under docs/ and README.md.
limits:
  max_turns: 60
tools:
  preset: none
  add: [read_file, write_file, edit, grep, glob, ls, bash, task_complete]
permissions:
  mode: smart
  rules:
    paths:
      deny: [".env", "**/*.pem", "secrets/**"]   # never read or write these
      ask: ["src/**"]                            # needs approval
    bash:
      allow_prefixes: ["git diff", "git status"] # skip the ask step
      deny: ['\bgit\s+push\b']                   # regex; deny always wins
```

Check it, then use it:

```bash
garuda agent check docs-writer
garuda run --agent docs-writer -t "Update the install section of README.md for Python 3.12"
```

```text title="What you should see"
· agent.ok: project/docs-writer resolves (garuda/build -> project/docs-writer)
    fix: Nothing to do.
```

**What happens**

- `extends` takes everything from the parent and applies your changes:
  settings merge key by key, lists replace, and your `instructions` are added
  after the parent's (`mode: replace` drops the parent's text instead).
- `tools.preset` is `all`, `read-only` or `none`; `add` and `remove` edit the
  result. MCP tools and tools you register are added on top.
- In `smart` mode the path and bash rules are checked on every call: deny beats
  allow, and in `garuda run` an "ask" is denied because nobody is there to
  approve it. On every platform, the example also denies
  `read_file({"path":".ENV"})`, `write_file({"path":"SECRETS/new.pem",...})`,
  searches rooted at `SECRETS`, and `bash({"command":"cat .ENV"})`. Equivalent
  spellings retain the same deny/ask decision through NFC normalization and
  casefolding, intentionally over-denying distinct case-sensitive files. Broad
  search results and shell indirection remain outside this argument screening.
- A name is looked up in the project (`.agent/agents/`, then
  `.garuda/agents/`), then in `~/.agent/agents/`, then among the packaged
  agents. `garuda/build` always means the packaged one.

**Watch for**

- Version 1 is strict. A misspelled field, an unknown tool or a duplicate key
  refuses the agent with a code and a fix, before anything runs:

    ```text title="What you should see for a misspelled field"
    ✗ agent.unknown_field: agent.unknown_field: .agent/agents/docs-writer.yaml: limits.max_turn: is not a version 1 field
        fix: Remove or rename limits.max_turn; `garuda agent show` lists the fields.
    ```

- An agent inside the project can't raise its own permission mode above
  `smart` (`agent.project_widening`). Raise `agents.project_ceiling` in
  `~/.agent/settings.yaml`, or pass `--permission-mode` for one run.
- Instructions are guidance, not enforcement. Use rules for anything that must
  not happen.

Every field is listed in the [Agent definitions guide](../harness/agent-definitions.md).

??? note "Have an older profile without `version: 1`? Migrate it"

    Older profiles (`permission_mode:`, `path_rules:`, `system_prompt:` at the
    top level, or an `agent.md` with front matter) keep working. To move one to
    version 1:

    ```bash
    garuda agent migrate .agent/agents/docs-writer.yaml           # preview
    garuda agent migrate .agent/agents/docs-writer.yaml --write   # replace it, keeping a backup
    ```

    ```text title="What you should see"
    [garuda] it resolves to exactly the same agent
    [garuda] preview only; --write replaces the file and keeps a backup
    ```

    If the version 1 form would behave differently, `--write` refuses
    (`agent.migrate_changes_behaviour`). Where it is only stricter, `--write`
    stops until you review it and pass `--accept-tightening`.

## See exactly what an agent will do

<p class="gd-facts">Changes files: no · Starts: no model, MCP server or hook</p>

**Use it when** you want to know which settings an agent really has, and where
each one came from, before you run it.

```bash
garuda agent list
garuda agent show docs-writer
garuda agent prompt docs-writer
```

```text title="What you should see (agent list)"
project/docs-writer          project   extends garuda/build Edits Markdown documentation
garuda/build                 packaged  Full-access agent for implementation work
garuda/consult               packaged  A bounded, read-only question-and-answer profile for a consulted role (G.2)
garuda/explore               packaged  Fast read-only codebase exploration
...
```

**What happens**

- `agent list` shows every agent, where it comes from, what it extends, and
  any agent a nearer file shadows.
- `agent show` prints every effective field with its source: `packaged`,
  `user`, `project`, `extends:<agent>` or `default`.
- `agent prompt` prints the system prompt section by section, with its size,
  an estimated token count, and a digest. Each run records the digest of the
  prompt it actually sent.
- Secrets are redacted unless you add `--raw`. Add `--json` for scripts.

## Inspect foreign instruction sources

<p class="gd-facts">Changes files: no · Reads: instruction files only · Imports: nothing</p>

**Use it when** a repository carries `AGENTS.md`, `GARUDA.md` and `CLAUDE.md`
files, perhaps nested or linked to each other, and you want to know which ones
Garuda loads.

```bash
garuda agent show garuda/build --workspace . --instruction-sources --json
garuda agent prompt garuda/build --workspace .
```

**What happens**

The first command inventories `AGENTS.md`, `GARUDA.md` and `CLAUDE.md`,
including nested copies, without activating foreign configuration. Each source
reports its path, scope directory, configured order, final static prompt order
(`precedence`), `loaded` status, `loaded_via` aliases, `shadowed_by`,
`duplicate_of`, unsupported front-matter keys and potential conflicts.
For example, with `AGENTS.md -> CLAUDE.md` and a root `GARUDA.md`, default
`first` mode loads `AGENTS.md`, marks `CLAUDE.md` loaded via that alias, and
marks `GARUDA.md` shadowed. Nested files are discovered but acquire no automatic
inheritance. Identical complete bytes or file identity identify duplicates;
differing text in overlapping directories is a potential conflict, with its
semantic meaning explicitly unknown.

The report also lists ignored legacy profile keys through the agent's inheritance
chain and effective field provenance with their `AgentProfile` projection owner
where known. It includes static prompt section sizes/digest and cap/trim
diagnostics: a loaded section can contain only part of its source. The second command
shows the exact sections. Unsupported version 1 fields still refuse activation;
the report retains that refusal and marks prompt loading unknown.

**Watch for**

- Foreign hooks, tools, MCP servers and permissions are always **not
  imported**. Front matter remains instruction text if you already explicitly
  load that file; its fields grant no execution authority.
- `.cursorrules`, `GEMINI.md`, vendor settings files and external harness
  prompt rules are not mapped by this slice.
- Default prompt loading and ordinary `agent show` output stay unchanged.
- This is a current static inspection, not historical evidence or an atomic
  workspace snapshot.

??? note "What discovery covers, and its bounds"

    Discovery covers the selected local workspace, user `AGENTS.md`, configured
    memory and effective explicit instruction references. It skips `.git`, `.hg`,
    `.svn`, `.venv`, `venv` and `node_modules`, never traverses directory symlinks,
    and reports other omissions/errors as partial coverage. Bounds are 10,000
    directory entries, depth 16, 256 sources, 256 KiB per source, 2 MiB total
    source reads and 256 potential conflict pairs. Broken/escaping links and special files refuse; unreadable,
    oversized or malformed content keeps unknown fields/digests.

## Get structured JSON back

<p class="gd-facts">Native runs · Checked against: a JSON Schema</p>

**Use it when** a program, not a person, reads the result.

Give the agent an output schema. In `.agent/agents/api-summary.yaml`:

```yaml title=".agent/agents/api-summary.yaml"
version: 1
extends: garuda/explore
description: List the public functions of a package as JSON
instructions:
  text: Read the source files and report each public function.
output:
  schema: schemas/api-summary.json
```

And `.agent/agents/schemas/api-summary.json`:

```json title=".agent/agents/schemas/api-summary.json"
{
  "type": "object",
  "required": ["functions"],
  "additionalProperties": false,
  "properties": {
    "functions": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["name", "summary"],
        "additionalProperties": false,
        "properties": {
          "name": {"type": "string"},
          "summary": {"type": "string"}
        }
      }
    }
  }
}
```

Read the result from Python:

```python
import asyncio

from garuda import SoftwareAgent


async def main():
    result = await SoftwareAgent(workspace=".", agent="api-summary").run(
        "List the public functions in src/calc"
    )
    print(result.output)


asyncio.run(main())
```

```text title="What you should see"
{'functions': [{'name': 'add', 'summary': 'add(a, b) returns the sum of a and b.'}, ...]}
```

**What happens**

- The agent must finish with a `result` that matches the schema. A wrong
  shape is sent back with the reasons, for at most two repair turns; then
  the run fails with `agent.output_invalid` and returns no output.
- The schema is checked when the agent loads. Unsupported keywords (such as
  `pattern` or `format`) and references outside the file are refused, not
  ignored.
- `garuda run --agent api-summary` works too: the validated value is in the
  session's `task_complete` event, and the terminal shows the summary.

**Watch for**

- A valid shape isn't proof the content is right. Add
  [checks](change-code.md#verify-the-result-with-your-own-check) for that.

### Delegate a typed result

Let a coordinator start the schema-bound agent:

```yaml title=".agent/agents/coordinator.yaml"
version: 1
extends: garuda/build
tools:
  subagents: [api-summary]
```

```bash
garuda run --agent coordinator -t "Ask @api-summary to inspect src/calc, then use its result"
```

When the coordinator calls `invoke_subagent`, the ordinary tool result keeps the
child's readable summary and carries its accepted JSON with schema and producer
identity. Small values arrive inline. Large values carry a parent-buffer
reference for exact `buffer_slice` character-range retrieval. A failed child,
exhausted schema repair or rejected completion supplies no validated value. If
the coordinator's admitted tools omit `buffer_slice`, a large value reports
delivery as unavailable instead of presenting clipped JSON as complete.

??? note "Read a large result in slices"

    For a referenced result, pass the complete receipt back on every slice:

    ```json
    {
      "buffer_id": "child-result-…",
      "start_char": 0,
      "end_char": 8192,
      "child_result_reference": {"…": "the complete reference from the handoff"}
    }
    ```

    Character offsets are zero-based and `end_char` is exclusive. The returned
    header reports the exact retained range and either `next_start=N` or `complete`.
    Frames shrink in UTF-8 bytes to the live output budget and are never recursively
    buffered. A missing or changed buffer, mismatched identity, byte count or digest,
    or non-canonical JSON returns an explicit retrieval error. Buffer-id-only calls
    remain supported for ordinary tool-output retrieval but do not verify a typed
    child-result receipt. Buffer files follow the normal session retention policy.

## Let the agent propose notes to remember

<p class="gd-facts">Changes memory: only after you accept · Needs: a terminal to review</p>

**Use it when** the agent keeps rediscovering the same facts about your
project.

Turn on note proposals in an agent:

```yaml title="In an agent definition"
memory:
  notes: propose
```

The agent gets a `remember` tool. Its proposals wait for you:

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

**What happens**

- A proposal changes nothing until you accept it at a terminal. A headless run
  can propose but never accept.
- Accepted project notes go to `.agent/memory.md`; user notes go to
  `~/.agent/memory.md`. Both load into later runs of agents that set
  `memory.notes: propose`, as reviewed information, not as instructions.

**Watch for**

- The packaged `build` agent does not set `memory.notes`, so make your own
  agent for this.
- Proposals are short (500 characters, ten per task), and anything that looks
  like a secret is refused.

## Retrieve reviewed notes with source evidence

<p class="gd-facts">Needs: notes you accepted · Search: lexical, this project only</p>

**Use it when** you want accepted notes back on demand, each labelled with
whether the files it was based on have changed.

The same `remember` tool can attach optional evidence when proposing a note:

```json title="remember arguments"
{"text":"Run make check for this project's tests.","scope":"project","sources":["Makefile"],"evidence":["session:563025e0#check"]}
```

Garuda fingerprints the referenced files through the active workspace Environment.
Each path must first pass the run's permission policy exactly as `read_file` on
that path would; a refused source refuses the whole proposal
(`memory.source_refused`) before any file is read.
Docker/remote project scope uses the owner's mount mapping, never the shared
`/workspace` execution path; an unavailable mapping refuses access.
The review displays those SHA-256 versions and evidence references before you
decide. Nothing accepts a proposal automatically. Repeated proposals with the same
text, scope and evidence within one root task reuse the original decision, even
across child sessions. A changed source version is different evidence.

After accepting at a terminal, retrieve relevant notes on demand:

```bash
garuda memory review --workspace .
garuda memory search "tests" --workspace . --max-chars 2000 --limit 5
```

**What happens**

An enabled agent can call `remember` with
`{"action":"search","query":"tests","max_chars":2000,"limit":5}`.
Search uses lexical word overlap, favors matches in note text, and returns only
accepted ledger decisions from the current project, including user-scope notes
originating there. Pending/rejected proposals and other projects are excluded.
It does not index manually written memory lines or session transcripts.

Results are labelled data. Referenced files that changed or disappeared make a
note **stale**, and so does deleting the note's line (its `garuda-note` marker)
from the memory file, which is how you remove an accepted note; missing
provenance, inaccessible/oversized sources, sources the agent's permission policy
does not allow, an unreadable memory file and exhausted source checks leave
freshness **unknown**. Search checks at most eight distinct
regular files with an observed size of at most 1 MiB each. A `current` label means
the observed bytes match the recorded version, not that the note's claim is verified.
Output defaults to 2,000 characters and five
notes, with hard maxima of 4,000 characters and ten notes; omissions are explicit.
The ledger scan is local and linear.

??? note "Superseding, expiry, conflicts and the ledger version"

    Optional `supersedes` lists accepted note ids in the same project and scope;
    only accepting the replacement marks those notes superseded. `expires_at` is an
    ISO timestamp with a timezone. Expired and superseded notes remain visible with
    stale labels. Different active notes sharing a referenced path are labelled as
    possible conflicts, with ids to inspect; this is conservative overlap detection,
    not semantic contradiction detection. Prefer current source and user instructions.

    Ledger version 2 adds optional provenance. Version 1 records migrate in memory
    with unknown provenance and keep their original review digests; the next decision
    write persists version 2. Reading never rewrites the ledger. Existing memory-file
    and prompt-loading behavior stays unchanged; freshness checks run on demand.

## Add a skill

<p class="gd-facts">Applies to: every run in this project · Format: compatible with Anthropic and OpenCode skills</p>

**Use it when** you have a repeatable procedure the agent should follow on
request, such as writing release notes.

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

```bash
garuda run -t "Write the release notes for the next version"
```

**What happens**

- Garuda adds a one-line index entry per skill to the agent's instructions.
  The agent opens the full `SKILL.md` only when the task needs it, which keeps
  the prompt small.

**Watch for**

- `allowed-tools` is advice to the model, not enforcement; `garuda agent
  check` warns when an agent lacks a tool a skill lists.
- The packaged `build`, `plan` and `explore` agents see project skills only;
  see below.

**Choose which skills an agent sees.** Skills come from this project
(`.agent/skills/`), then `~/.agent/skills/`, then the packaged ones (none ship
today); when two share a name, the nearer one wins. The packaged `build`,
`plan` and `explore` agents are older-format profiles: they see project skills
only and do not load `~/.agent/AGENTS.md`. Your own version 1 agent (for
example one that `extends: garuda/build`) sees all sources. An agent can narrow
the set:

```yaml title="In an agent definition"
skills:
  from: [project]            # ignore user skills
  include: [release-notes]   # only these (omit for all; [] for none)
  load: index                # names only, read on demand; `full` puts every body in the prompt
```

## Connect MCP tools

<p class="gd-facts">Applies to: every run in this project · Needs: an MCP server</p>

**Use it when** the agent needs tools from another system, such as an issue
tracker, documentation search, or a database.

Create `.agent/mcp.json`:

```json title=".agent/mcp.json"
{
  "mcpServers": {
    "docs-files": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "./docs"]
    },
    "issues": {
      "url": "https://mcp.example.com/mcp"
    }
  }
}
```

Check it, trust its servers, then connect and list the tools:

```bash
garuda mcp list --no-connect
garuda mcp trust
garuda mcp list
```

**What happens**

- `command` servers start as local processes over stdio. `url` servers are
  reached over HTTP.
- A server defined in the project's own config doesn't start, and its URL isn't
  contacted, until you trust it. `garuda mcp trust` shows what each server
  would run and records your answer for that exact entry in this repository.
  It asks at a terminal; in a script, review the servers and pass `--yes`.
  Editing the entry or an identified launch file means trusting it again.
  Until trusted, runs skip the server with `agent.untrusted_project_code`.

??? note "What trust binds: launch files, module trees and unpinned code"

    For example, `node --require=./hook.js server.js` binds both JavaScript files, and
    `python3 -m srv` binds the local module's directory tree; `python3 app/main.py`
    binds the `app/` tree, including sibling imports. `python3 -m pkg` binds the
    package tree. Every tree has the same 4,096-entry limit and excludes
    `__pycache__`, `.pyc` and `.pyo`. Project Python launches set
    `PYTHONDONTWRITEBYTECODE=1` and `PYTHONPYCACHEPREFIX` to a Garuda-owned cache
    outside the repository, so repository bytecode is ignored. Stdio launches use
    the workspace root as their working directory. Sourceless bytecode and Python
    flags that bypass cache isolation refuse launch. Separated `-r`/`--require`/`--import`/
    `--loader` values and attached `--option=path` files are also bound. Discovery
    never imports the project. Consent names the bound trees. Code-loading env
    variables such as `NODE_OPTIONS`, `PYTHONPATH` or `LD_PRELOAD`, package runners,
    and unresolved modules or code/path operands display **code not pinned** with
    reasons before approval. Garuda stores `code_pinned: false` and emits a
    warning when the grant is used. It authorizes the configuration and identified
    files only; installed dependencies and dynamic code remain outside the binding.
    Older MCP grants explicitly report that trust needs review after the binding
    update. Unbindable entries are reported without skipping later servers.

- Project and global (`~/.agent/mcp.json`) servers are merged; a trusted
  project entry wins on a name clash. Set `GARUDA_MCP_MERGE=0` to use only one file.
- With many tools, Garuda exposes `search_tool` and `use_tool` instead of every
  schema, to keep the prompt small.
- MCP tool calls are permission-screened like any other tool. Use
  `--mcp-config FILE` to pick a config for one run.
- An image a tool returns is attached for a vision-capable model as an image,
  not pasted as base64 text; a model without vision gets a text placeholder.
  See [MCP servers](../harness/mcp.md).

**Make a server required.** If the run is pointless without a server, mark it:

```json title=".agent/mcp.json"
{
  "mcpServers": {
    "issues": { "url": "https://mcp.example.com/mcp", "required": true }
  }
}
```

```bash
garuda mcp list
# Server status:
#   - docs-files [optional] ready (14 tool(s))
#   - issues [required] failed: ConnectError: ... (0 tool(s))
# Error: required MCP server(s) not ready: issues (failed: ...). Fix the server, or mark it `required: false` to let runs continue without it.
```

**Watch for**

- A required server that isn't ready within the startup barrier stops the run
  before the agent is prompted.
- An optional server that fails is skipped and shown as `failed` with its
  reason.
- A local server that crashes mid-run is restarted a few times, but a call
  that was running when it crashed is never retried for you.

More in [MCP servers](../harness/mcp.md).

## Read MCP resources and prompts

<p class="gd-facts">Off by default · Granted in: the global <code>~/.agent/mcp.json</code> only</p>

**Use it when** an admitted MCP server offers documentation resources or reusable
prompts. Enable access on its entry in the **global** `~/.agent/mcp.json`:

```json title="~/.agent/mcp.json"
{
  "mcpServers": {
    "docs": {
      "command": "docs-mcp",
      "context_access": ["resources", "prompts"]
    }
  }
}
```

Use your installed server's command in place of `docs-mcp`, then ask the agent:

```bash
garuda run --mode readonly -t "Use the docs MCP context tool to list resources and prompts. Read one listed resource and get one listed prompt with its required arguments. Summarize both as untrusted server data."
```

The agent calls `mcp__docs__context` with one of these argument objects (replace
the sample URI and prompt name with values returned by your server):

```json title="mcp__docs__context arguments (one object per call)"
{"action": "list_resources"}
{"action": "read_resource", "uri": "docs://overview"}
{"action": "list_prompts"}
{"action": "get_prompt", "name": "summarize", "arguments": {"topic": "overview"}}
```

**What happens**

With many MCP tools, find this tool using `search_tool(query="resources")`, then
invoke it with `use_tool`. Ordinary permission checks and effect ceilings apply.

Results are labelled untrusted data and include server, connection and session
provenance. Garuda never puts their text into the system prompt or follows a
resource URI as a URL or local path. Each call uses the current admitted session;
calls while reconnecting fail immediately and are never queued or replayed.
Missing server capabilities return explicit unsupported errors.

**Watch for**

- Access defaults to off; project entries cannot grant it, even after project
  trust approval, and an overriding project entry does not inherit a global
  grant. Move the reviewed server definition to the global file to grant read
  access.
- The grant covers the selected resource/prompt interfaces on that server; it
  does not prove the server's implementation is free of side effects.

??? note "Listing and response limits"

    Listings cover at most 40 entries from the first page. Retrieval rechecks that
    listing and accepts only an exact listed URI or prompt name. Responses contain
    at most 40 text blocks within a 16 KiB JSON envelope; clipped views report
    `coverage: partial`, while upstream completeness and omitted source bytes stay
    unknown. Prompt arguments are limited to 32 declared string values of at most
    4096 characters each. Binary/embedded content is omitted with partial coverage.
    Resource templates, further pages and subscriptions are unsupported.

## Navigate code with a language server

<p class="gd-facts">Applies to: every native run on your machine · Needs: a language server installed locally</p>

**Use it when** text search keeps finding the wrong thing: aliases, re-exports
and inherited methods need the definition a language server resolves, not a
spelling match.

Name the server in your **global** `~/.agent/settings.yaml` (never the project's):

```yaml title="~/.agent/settings.yaml"
language_servers:
  - name: pyright
    command: pyright-langserver
    args: ["--stdio"]
    extensions: [py, pyi]
```

Check what a run would use. This reads configuration only and starts nothing:

```bash
garuda lsp list
```

Then ask as usual; the agent gets an `lsp` tool:

```bash
garuda run -t "Find every caller of load_profile, following re-exports"
```

**What happens**

- The `lsp` tool answers `definition`, `references`, `hover`, `symbols` and
  `diagnostics` for one file, using 1-based lines and character columns as
  `read_file` shows them. `status` reports each server's state without
  starting it.
- The server starts on the first request, in the workspace root, and stops with
  the run. A server that is missing, fails to start in time, or exits is
  reported as failed and is not restarted. A slow request is cancelled after
  the configured `request_timeout`.
- Diagnostics are tied to the file version Garuda last sent. Older ones are
  labelled stale, ones the server didn't tie to a version are labelled
  unknown, and none at all is never reported as a clean file.
- A request the server didn't declare support for is refused by name. Server
  requests to edit files are refused. Path rules screen the file you ask about
  and hide results in denied files.

**Watch for**

- `language_servers` in a project's `settings.yaml` is ignored and reported, so
  a repository can't choose what runs. Only local workspaces are served; Docker,
  remote, tmux and sandbox runs get an explicit refusal.
- The tool is labelled read-only because Garuda only sends read requests, but
  the server itself is not confined and may write caches or index files.
- Results honor path permissions before Garuda reads source for excerpts or
  column conversion. An "ask" path needs approval through the normal
  permission broker; a denial or an unavailable approval withholds that
  location.

## Preview and apply a semantic refactor

<p class="gd-facts">Needs: the language server above · Local workspaces only · Preview first, then apply</p>

**Use it when** you rename a symbol, or apply a code action, across the
workspace and want to see every replacement before a file is written.

With the global language-server configuration above, ask the native agent:

```bash
garuda run -t "Preview renaming helper to renamed across this workspace, inspect every replacement, then apply the preview and run the relevant tests"
```

The agent first calls the read-only `lsp` tool, for example:

```json title="lsp arguments"
{"action":"rename","path":"main.py","line":1,"column":14,"new_name":"renamed"}
```

**What happens**

The result includes `preview_token` and every file's `document_version`,
`sha256` and `edits` (each `range` is `[start_line, start_column, end_line,
end_column]`, 1-based character columns, with an exclusive end). No file is
written by preview. To list code actions at a position, use `action: code_action`
with the same path/line/column; add the exact `title` from that list to preview
one. Optional `end_line` and `end_column` select a range.

After inspecting the preview, the agent calls `lsp_apply`. It is offered only to a
profile whose tools may write files (such as `build`); a `tools: {preset: read-only}`
or `preset: none` profile keeps `lsp` but not `lsp_apply` unless it adds a writer,
for example `tools: {preset: read-only, add: [edit]}`:

```json title="lsp_apply arguments"
{"preview_token":"<token returned by lsp in this run>"}
```

Every target passes the ordinary write permission screen, including any approval
rules. Any changed file refuses the whole edit; request a fresh preview after
reviewing the change. Successful apply reports `applied` for each file. Failed
writes trigger restoration of all attempted files, reported as `restored` or
`rollback_failed`; untouched files report `not_written`. Inspect any restoration
failure before continuing. A write attempt consumes the token.

**Watch for**

- This supports existing local workspace files only. File create/rename/delete
  operations, symlink aliases, overlapping edits, code actions containing
  commands, and unresolved actions are refused.
- Any file that changed after the preview refuses the whole edit; request a
  fresh preview.
- Diagnostics are advisory, so run the relevant authorized checks after
  applying.

??? note "Preview bounds and rollback"

    Previews are bounded (32 files, 256 edits,
    4 MiB of source/result text each, 12,000 output bytes or the smaller live
    inline allowance), and only the four most
    recent are retained in the run. Larger refactors need smaller previews. The
    Environment provides compensating rollback, not a cross-file transaction;
    external concurrent writers can still race an apply.

## Block or log tool calls with a hook

<p class="gd-facts">Configured in: <code>~/.agent/settings.yaml</code> · Runs: your shell command before or after a tool</p>

**Use it when** a rule is easier to write as a script than as a permission
pattern, or you want your own log of every tool call.

Save `~/.agent/hooks/no-rm.sh` and make it executable (`chmod +x`):

```sh title="~/.agent/hooks/no-rm.sh"
#!/bin/sh
# Block any bash call that runs rm. Exit 2 blocks; exit 0 allows.
if python3 -c 'import json,sys; sys.exit(0 if "rm " in json.load(sys.stdin)["arguments"].get("command", "") else 1)'; then
  echo "rm is not allowed here" >&2
  exit 2
fi
exit 0
```

Register it:

```yaml title="~/.agent/settings.yaml"
hooks:
  before_tool:
    - match: "bash"
      command: "~/.agent/hooks/no-rm.sh"
      timeout: 10
```

```text title="What you should see when the hook blocks a call"
Hook command '~/.agent/hooks/no-rm.sh' blocked tool bash (exit code 2)
```

**What happens**

- A hook receives the event as JSON on stdin: `event`, `tool` and
  `arguments` (and the result, for `after_tool`).
- A `before_tool` hook is a guard: exit 0 allows the call and exit 2 blocks
  it.

**Watch for**

- A `before_tool` hook fails closed: anything other than exit 0 (another exit
  code, a crash, a timeout) blocks the call too. Add `on_failure: allow` to
  make one of your own hooks advisory.
- Hooks in a project's `.agent/settings.yaml` run only if you set
  `trust_project_hooks: true` in your global settings, and they always fail
  closed.

More in [Hooks](../harness/hooks.md).

## Remind the agent after relevant tool calls

<p class="gd-facts">Configured in: <code>~/.agent/settings.yaml</code> · Advisory · Native harness</p>

**Use it when** the agent should get a short note after certain tool calls,
for example a reminder to check which settings apply after it reads a YAML
file.

Add this to your global `~/.agent/settings.yaml` to remind a native agent to
check effective configuration after reading a YAML file:

```yaml title="~/.agent/settings.yaml"
reminders:
  max_injections: 8
  rules:
    - id: verify-effective-config
      text: "Before changing configuration, verify which settings actually apply."
      max_injections: 2
      when:
        tool: read_file
        outcome: success
        arguments:
          path: {glob: "*.yaml"}
```

```bash
garuda run --mode readonly -t "Read .agent/settings.yaml and explain the effective settings"
```

**What happens**

If that completed read matches, the next existing turn receives a note labelled
`[reminder id=verify-effective-config source=".../settings.yaml" count=1; advisory]`.
It never interrupts a tool-result block or creates another turn. Repeated
identical calls are deduplicated; different calls can remind again up to the
rule limit and the shared run limit. Permission and completion checks still apply.

Use `literal` instead of `glob` for a full, case-sensitive argument-string
comparison. To remind after an observed tool error, use
`when: {event: tool_result, outcome: error}`.

**Watch for**

- No rules load by default.
- Project rules in `.agent/settings.yaml` or legacy `.garuda/settings.yaml`
  are reported and ignored unless you enable the existing **global**
  `trust_project_hooks: true` opt-in. This opt-in also enables project shell
  hooks; keep rules global if you do not want to grant that broader trust.
- Malformed rules produce a `reminder.invalid` warning and are skipped; global
  `reminders.strict: true` makes them refuse loading.

Source and cumulative
trigger/injection/duplicate/cap counts are in the dashboard's existing run JSON
at `GET /api/runs/<session-id>` under `trajectory.reminders`, and in bounded
`reminder` records in the session event log. Logs omit reminder text, tool
arguments, results and model reasoning. Matching limits and the full schema are
in [Hooks: reminders](../harness/hooks.md#reminders).

## Add your own Python tools

<p class="gd-facts">Applies to: runs where you opt in · Runs: repository code on your machine</p>

**Use it when** no built-in or MCP tool does what you need.

Create `.agent/tools/word_count.py`:

```python title=".agent/tools/word_count.py"
from garuda.tools.protocol import ToolEffect
from garuda.types import ToolResult


class WordCountTool:
    name = "word_count"
    description = "Count the words in a text file in the workspace."
    effect = ToolEffect.READ_ONLY
    parameters = {
        "type": "object",
        "properties": {"path": {"type": "string", "description": "File to count"}},
        "required": ["path"],
    }

    async def execute(self, arguments, env, ctx):
        text = await env.read_file(arguments["path"])
        return ToolResult(tool_call_id="", content=f"{len(text.split())} words")


TOOLS = [WordCountTool]
```

Opt in for one run:

```bash
garuda run --load-project-tools -t "How many words are in README.md?"
```

**What happens**

- Garuda imports every `.agent/tools/*.py` module and loads the tools listed in
  `TOOLS` (or returned by `get_tools()`).

**Watch for**

- Importing a module **runs its code**, so a repository can never turn this on
  by itself. Opt in per run with `--load-project-tools`, or for all projects
  with `load_project_tools: true` in `~/.agent/settings.yaml`.
- Project hooks follow the same rule, with `trust_project_hooks: true`. See
  [What a repository can and cannot do](../harness/project-instructions.md#what-a-repository-can-and-cannot-do).

## Next steps

<div class="grid cards" markdown>

-   :material-call-split: **Level 4 · Run work in parallel**

    ---

    Run several tasks at once.

    [:octicons-arrow-right-24: Next level](parallel.md)

-   :material-card-account-details-outline: **Agent definitions**

    ---

    Every field of an agent definition.

    [:octicons-arrow-right-24: Read](../harness/agent-definitions.md)

-   :material-account-group-outline: **Level 5 · Build a team of roles**

    ---

    Put your agents on roles and flows.

    [:octicons-arrow-right-24: Open](teams.md)

-   :material-connection: **MCP servers**

    ---

    Trust, required servers and tool search in full.

    [:octicons-arrow-right-24: Read](../harness/mcp.md)

</div>
