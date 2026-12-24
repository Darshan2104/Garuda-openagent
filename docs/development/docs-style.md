# Writing these docs

How a page in these docs is laid out, which building blocks it may use, and which checks it must pass.

## Who the docs are for

A reader who has never used Garuda. They should be able to answer three
questions quickly:

1. How do I run one agent with Garuda's own (native) harness?
2. How do I run a workflow on the coding-agent subscriptions I already pay for?
3. How do I define my own workflow?

Write for that reader: short sentences, everyday words, one idea per
paragraph. Name a term once, explain it once, then keep using the same word.

## Layout of a page

Every how-to and feature page follows the same order, so a reader always
knows where to look.

| Part | What goes there |
|---|---|
| Title and one sentence | The `# Title`, then one sentence saying what the page gets you. It is shown larger. |
| Before you start | What the reader needs: an install, a login, a file. Leave it out when nothing is needed. |
| Quick example | The smallest command or file that works, and what it prints. |
| Steps or sections | The main content: numbered steps for a task, `##` sections for a feature. |
| Examples | Real, copy-paste examples, each with a sentence on when to use it. |
| Good to know | Limits, safety notes and common mistakes, as callouts. |
| Next steps | Two to four cards linking to what to read next. |

Keep every existing heading that other pages link to. The site build fails on
a link to a heading that no longer exists.

## Building blocks

### Cards

Use a card grid for choices and for "Next steps". A card with exactly one
link is clickable as a whole. Add `gd-three` to the classes
(`grid cards gd-three`) for three cards in a row on wide screens.

```markdown
<div class="grid cards" markdown>

-   :material-rocket-launch: **Your first flow**

    ---

    Plan, build and review one change with two models.

    [:octicons-arrow-right-24: Start](../workflows/first-flow.md)

</div>
```

### Numbered steps

Wrap an ordered list in `gd-steps`. The first line of each item is the step
title; indent everything else in the step by four spaces.

````markdown
<div class="gd-steps" markdown>

1.  **Install Garuda**

    ```bash
    garuda --version
    ```

2.  **Run a task**

    Text, code blocks, tabs and callouts all work inside a step.

</div>
````

### Tabs for alternatives

Use tabs when the reader picks one of several ways: a harness, an operating
system, a model source. Tabs with the same labels switch together across the
page, so keep labels identical (`Claude Code`, `Codex`, `Native harness`,
`macOS`, `Linux`).

```markdown
=== "Claude Code"

    Text and code for Claude Code.

=== "Codex"

    Text and code for Codex.
```

### Code with a title, and what the reader should see

Give a file example its file name, and show output in a second block titled
"What you should see".

````markdown
```yaml title="garuda.yaml"
roles:
  coder:
    harness: claude
```

```text title="What you should see"
flow completed
```
````

### Callouts

| Callout | Use it for |
|---|---|
| `!!! note` | Something useful that is not needed to finish the task |
| `!!! tip` | A shortcut or a better way |
| `!!! warning` | Something that can lose work, cost money or weaken safety |
| `??? question "…"` | A collapsed answer to a common question |

### Before you start

One line under the lead sentence saying what the reader needs. The `markdown`
attribute makes links and backticks inside it work.

```markdown
<p class="gd-facts" markdown>**Before you start:** [install Garuda](../guides/getting-started.md) and log in to Claude Code.</p>
```

### Labels

Short inline labels: `<span class="gd-pill">Linux only</span>`,
`<span class="gd-pill gd-pill--brand">No API key</span>`,
`<span class="gd-pill gd-pill--gold">New</span>`.

### Diagrams

Use a Mermaid diagram when a picture is shorter than the words. Keep it to
about eight boxes, label the arrows, and link boxes to the page that explains
them with a `click` line. Readers can zoom, drag and open any diagram full
screen.

```markdown
```mermaid
flowchart LR
  plan["plan"] --> build["build"] --> review["review"]
  click plan "../../workflows/roles/" "Roles"
```
```

Three things break or spoil a diagram, and neither the site build nor the
link check catches them, so look at the page in a browser:

- `call` and `end` are reserved words. As a node id they stop the diagram
  from rendering, and the page shows its source instead.
- An edge label that ends in `=` must be in quotes. Quote every edge label.
- A wide left-to-right diagram shrinks to fit, so its text gets tiny. Past
  about six boxes, draw it top-down (`flowchart TD`).

The interactive explainers are blocks kept in `docs/_snippets/` and pulled
into a page with one line. Their script is
`docs/assets/javascripts/explainers.js`; each block still reads correctly
with scripts turned off. Links inside a block are relative, so each block
works only at one depth:

| Block | Line to add | Where it may go |
|---|---|---|
| How Garuda fits together | `--8<-- "docs/_snippets/fit-together.md"` | A page directly in `docs/` (the home page) |
| Which path is for me | `--8<-- "docs/_snippets/path-chooser.md"` | A page one folder below `docs/` |
| A flow, step by step | `--8<-- "docs/_snippets/flow-stepper.md"` | A page one folder below `docs/` |
| How a tool call is screened | `--8<-- "docs/_snippets/tool-call-screening.md"` | A page one folder below `docs/` |

## Rules

- **Every command must be real.** `scripts/check_docs.py --commands` checks
  each `garuda …` command in a code block or inline span against the real
  command line. Do not invent flags.
- **Every claim must match the code.** Check behaviour against the code, the
  command's `--help` and the [CLI](../reference/cli.md) and
  [configuration](../reference/configuration.md) references before writing it.
- **Do not state test counts**, and do not repeat a table row.
- **New pages need a navigation entry** in `mkdocs.yml`.
- **Do not move or rename a page** without adding a redirect in `mkdocs.yml`.

## Checks to run

```bash
python scripts/check_docs.py
python scripts/check_docs.py --commands
mkdocs build --strict
python scripts/check_diagram_links.py site
python -m pytest -q tests/test_docs_contract.py tests/test_docs_flow_diagrams.py
```

## Search and theme files

Each folder's `.meta.yml` sets how its pages rank in search: user guides are
boosted, `development/` is lowered, and `archive/`, `plans/`, `design/` and
`roadmap/` are left out. A page can override its folder with `search:` in its
front matter. Template overrides, such as the "Page not found" page, are in
`docs/_theme/`.
