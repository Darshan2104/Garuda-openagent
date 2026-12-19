# Recipes

Save a short sequence of native agent steps in one YAML file and run it again with different details.

A recipe is a YAML file that lists native agent steps to run in order, with
parameters you fill in on the command line. `garuda recipe run` checks the
whole file first, then runs the steps one after another, passing each step's
answer to the next.

```mermaid
flowchart LR
  file["Recipe file<br/>+ --param values"] -->|"checked first"| s1["Step 1<br/>agent: plan"]
  s1 -->|"final message"| s2["Step 2<br/>agent: build"]
  s2 -->|"final message"| s3["Step 3<br/>agent: build"]
  s3 --> out["Printed result<br/>per step"]
```

## When to use it

Use a recipe when you repeat the same short sequence on Garuda's native
harness, such as plan, then build, then test, and only the details change.

!!! note "Recipe or flow?"
    Use a [flow](../workflows/index.md) instead when steps should run on Claude
    Code or Codex, when you want typed outputs between steps, independent
    review, acceptance checks or resume after a stop. Recipes have none of
    those.

## Before you start

Recipe steps run the native harness, so you need a provider API key. A Claude Code
or Codex subscription alone cannot run a recipe.

## Quick example

Save this as `fix-and-test.yaml`:

```yaml title="fix-and-test.yaml"
name: fix-and-test
description: Analyze an issue, implement a fix, and run tests
parameters:
  - name: issue
    type: string
    required: true
  - name: test_command
    type: string
    default: "pytest"
steps:
  - agent: plan
    prompt: "Analyze this issue and propose a fix plan: {{issue}}"
  - agent: build
    prompt: "Implement the fix for: {{issue}}"
  - agent: build
    prompt: "Run {{test_command}} and fix any failures related to: {{issue}}"
```

Run it:

```bash
garuda recipe run fix-and-test.yaml --param issue="Login fails when the email has uppercase letters" --param test_command="pytest -q"
```

Each step's final message is printed under a marker:

```text title="What you should see"
--- Step 1 (ok) ---
(the plan step's final message)
--- Step 2 (ok) ---
(the build step's final message)
--- Step 3 (ok) ---
(the test step's final message)
```

Recipe steps run the native harness, so this needs a provider API key.

## Example: a read-only review before every release

Use this when the same two questions are asked of every release branch and
nothing should be edited. Both steps run in `readonly` mode:

```yaml title="release-review.yaml"
name: release-review
description: Map what changed, then look for risks
parameters:
  - name: area
    type: string
    required: true
steps:
  - agent: explore
    mode: readonly
    prompt: "List the files under {{area}} and summarize what each one does"
  - agent: reviewer
    mode: readonly
    prompt: "Using the summary above, list the riskiest code in {{area}} and say why"
```

```bash
garuda recipe run release-review.yaml --param area=src/api
```

The second step receives the first step's summary under
`## Prior step output`.

## The file

| Key | Required | Meaning |
|---|---|---|
| `name` | No | The recipe's name; defaults to the file name |
| `description` | No | Free text |
| `parameters` | No | A list of parameters, each with `name` (letters, digits, underscores), `type` (a label; default `string`, not enforced), `required` (`true` or `false`, default `false`) and `default` |
| `steps` | Yes | A non-empty list of steps |
| `steps[].agent` | Yes | An agent name, such as `plan`, `build`, `explore` or your own |
| `steps[].prompt` | Yes | The step's task. `{{name}}` is replaced by that parameter's value |
| `steps[].mode` | No | `standard` (default), `interactive`, `readonly`, `eval` or `rigorous` |

Any other key is refused.

## What happens

1. Garuda loads and checks the file, the parameters and every step's agent
   before it prepares a workspace or runs anything.
2. `{{name}}` takes the value from `--param name=VALUE`, else the parameter's
   `default`.
3. Steps run in order in one workspace. From the second step on, the previous
   step's final message is appended to the prompt under `## Prior step output`.
4. Each step's final message is printed under `--- Step N (ok) ---` or
   `--- Step N (failed) ---`.
5. The recipe stops at the first failed step and says how many later steps did
   not run.

The whole recipe holds one workspace lease, so another writer cannot edit the
same workspace in the middle of it.

## Options

| Flag | Use |
|---|---|
| `RECIPE` | Path to the recipe file |
| `--param KEY=VALUE` | A parameter value (repeatable) |
| `--workspace DIR` | Workspace (default: current directory) |
| `--workspace-kind KIND` | `local` (default), `sandbox`, `tmux`, `docker` or `remote` |
| `--docker-image IMAGE`, `--docker-host HOST` | For the `docker` and `remote` kinds |
| `--model`, `--reasoning-model`, `--collection-model`, `--no-collection` | Model selection, as for `garuda run` |
| `--agents-dir DIR` | Where to find agent definitions |
| `--mcp-config PATH` | An explicit MCP configuration |

Exit codes: `0` when the last step succeeded, `1` when a step failed, `2` when
the recipe was refused before any step ran (including a `--param` that is not
`KEY=VALUE`).

## Errors

Every refusal prints `Error: CODE: message` and exits `2` before any step runs.

| Code | Cause |
|---|---|
| `recipe.not_found` | No file at that path |
| `recipe.unreadable` | The file could not be read |
| `recipe.invalid` | Not valid YAML, an unknown key, an empty `steps`, an unknown `mode`, or a `{{name}}` that is not a declared parameter |
| `recipe.param_missing` | A required parameter has no value and no default |
| `recipe.param_unknown` | A `--param` the recipe does not declare |
| `recipe.agent_not_found` | A step's agent does not resolve; `garuda agent list` shows the names |

## Limits and gotchas

!!! warning "A recipe cannot be resumed"
    Steps are not saved as separate sessions, and a recipe cannot be resumed.
    Run it again, or use a flow.

- Steps share context only through the appended prior output, not the
  conversation.
- `type` on a parameter is not checked; every value is substituted as text.
- There is no `--json` output. Parse the step markers or use a flow.

## Next steps

<div class="grid cards" markdown>

-   :material-school: **Tutorial: run a multi-step recipe**

    ---

    Write a recipe and run it, step by step.

    [:octicons-arrow-right-24: Follow the tutorial](../use-cases/automate.md#run-a-multi-step-recipe)

-   :material-account-cog-outline: **Agent definitions**

    ---

    Make the agents your steps use.

    [:octicons-arrow-right-24: Agent definitions](../harness/agent-definitions.md)

-   :material-sitemap-outline: **Defining flows**

    ---

    The alternative that runs on Claude Code and Codex, with review and resume.

    [:octicons-arrow-right-24: Defining flows](../workflows/defining-flows.md)

-   :material-console: **`garuda recipe run`**

    ---

    Every flag, in the CLI reference.

    [:octicons-arrow-right-24: CLI reference](../reference/cli.md#garuda-recipe-run)

</div>
