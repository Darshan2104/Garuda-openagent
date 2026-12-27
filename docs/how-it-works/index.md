# Blog: how Garuda works

Short explainers on how each part of Garuda works inside, one mechanism per post, for a developer who has not read the code.

Garuda has two pillars. The native harness is Garuda's own agent loop: `garuda run` and `garuda chat` drive a model through tools, permissions, skills, MCP servers and recorded sessions. Multi-agent workflows are the second pillar: roles and flows in `garuda.yaml` run steps on external harnesses such as Claude Code and Codex over ACP, or on the native harness. You start a flow yourself, or a [trigger](../features/triggers.md) starts it on a schedule or an event. The how-to pages explain how to use each feature. These posts explain what happens inside, in the order it happens.

```mermaid
flowchart TD
  you["You<br/>CLI, dashboard or Python"] -->|"garuda run, garuda chat"| loop["Native harness<br/>turn loop"]
  you -->|"garuda flow run"| engine["Flow engine<br/>steps, journal, receipts"]
  loop -->|"each tool call"| screen["Permission screen"]
  screen -->|"allowed"| workspace["Workspace<br/>local, sandbox, Docker"]
  loop -->|"every event"| sessions["Sessions on disk"]
  engine -->|"native step"| loop
  engine -->|"harness step over ACP"| harness["Claude Code, Codex<br/>and other harnesses"]
  harness -->|"every event"| sessions
  click loop "native-harness-loop/" "How the native harness runs a task"
  click screen "permissions/" "How a tool call gets screened"
  click workspace "workspaces/" "How workspaces isolate commands"
  click sessions "sessions/" "How sessions are recorded and resumed"
  click engine "flow-engine/" "How a flow runs, step by step"
  click harness "acp/" "How Garuda drives another harness over ACP"
```

Click a box to open its explainer.

## How each post is laid out

Each post starts with a one-sentence summary, a diagram and a short "in one paragraph" summary with an "in brief" list, then walks through the mechanism step by step. It names the modules involved so you can follow up in the source, says why the design is the way it is, and ends with cards linking to the next post and to the matching how-to page.

## Suggested reading order

New to Garuda's internals? Read these four first, in this order. They cover one agent, then one external harness, then several agents working together.

<div class="gd-steps" markdown>

1.  **[How the native harness runs a task](native-harness-loop.md)**

    One agent, one loop: prompt, model call, tool calls, completion.

2.  **[How a tool call gets screened](permissions.md)**

    What stands between the model and your files.

3.  **[How Garuda drives another harness over ACP](acp.md)**

    How Claude Code or Codex takes the place of the native harness.

4.  **[How a flow runs, step by step](flow-engine.md)**

    How several agents take turns on one change, and how the run survives a stop.

</div>

After that, read whichever post matches what you are working on. Within each group below, the posts are in reading order.

## The harness

What happens when one agent runs on Garuda's own loop.

<div class="grid cards" markdown>

-   :material-sync: **How the native harness runs a task**

    ---

    Prompt assembly, the turn loop, tool calls, completion and budgets.

    [:octicons-arrow-right-24: Read](native-harness-loop.md)

-   :material-shield-check-outline: **How a tool call gets screened**

    ---

    Rule sources, decision order, allow, ask and deny, and parked approvals.

    [:octicons-arrow-right-24: Read](permissions.md)

-   :material-text-box-outline: **How the harness manages context**

    ---

    What is in the window, bounded tool output, compaction, context packs and forks.

    [:octicons-arrow-right-24: Read](context.md)

-   :material-toolbox-outline: **How tools, skills and MCP servers are loaded**

    ---

    The tool registry, skills loaded on demand, MCP tools and resources, hooks and reminders.

    [:octicons-arrow-right-24: Read](tools-skills-mcp.md)

-   :material-history: **How sessions are recorded and resumed**

    ---

    The files on disk, events, resume, fork and background runs.

    [:octicons-arrow-right-24: Read](sessions.md)

-   :material-cube-outline: **How workspaces isolate commands**

    ---

    Local, tmux, Docker, OS sandbox and worktrees with a checked merge.

    [:octicons-arrow-right-24: Read](workspaces.md)

</div>

## Workflows

What happens when several agents work on one task, on the subscriptions you already have.

<div class="grid cards" markdown>

-   :material-connection: **How Garuda drives another harness over ACP**

    ---

    Process launch, sessions, prompts, event mapping, approvals and stop reasons.

    [:octicons-arrow-right-24: Read](acp.md)

-   :material-sitemap-outline: **How a flow runs, step by step**

    ---

    Loading `garuda.yaml`, step launch, the journal and receipts, parallel groups, retries and resume.

    [:octicons-arrow-right-24: Read](flow-engine.md)

-   :material-hand-extended-outline: **How agents hand work to each other**

    ---

    Artifacts, review packets, round briefs and fenced untrusted text.

    [:octicons-arrow-right-24: Read](handoff.md)

-   :material-check-decagram-outline: **How checked flows prove the result**

    ---

    Owned workers, a closed process tree, evidence, checks and review bound to the exact candidate.

    [:octicons-arrow-right-24: Read](checked-flows.md)

-   :material-timer-sand: **How one step runs for hours**

    ---

    The turn loop, continue, rotate or pause, the silence watchdog and checkpoints.

    [:octicons-arrow-right-24: Read](long-steps.md)

-   :material-battery-clock-outline: **How quota recovery works**

    ---

    Detecting a usage limit, waiting for the reset and the hourly tick that continues the flow.

    [:octicons-arrow-right-24: Read](quota-recovery.md)

</div>

## Around both

How a Python program reaches the harness and the flow engine.

<div class="grid cards" markdown>

-   :material-language-python: **How the SDK maps onto the runtime**

    ---

    What `SoftwareAgent.run`, `Conversation` and `Flows` do underneath, natively or on another runtime.

    [:octicons-arrow-right-24: Read](sdk.md)

</div>

## The long read

[Inside Garuda](https://darshan2104.github.io/Garuda-openagent/blog/) is a single long article that tours the whole system with animated diagrams. The posts here go one level deeper on each topic.

## Next steps

<div class="grid cards" markdown>

-   :material-play-circle-outline: **Use the native harness**

    ---

    The how-to pages for `garuda run` and `garuda chat`.

    [:octicons-arrow-right-24: The Garuda harness](../harness/index.md)

-   :material-account-group-outline: **Run and define workflows**

    ---

    Roles, flows and review rounds in `garuda.yaml`.

    [:octicons-arrow-right-24: Multi-agent workflows](../workflows/index.md)

-   :material-code-braces: **Call Garuda from Python**

    ---

    The SDK pages, with complete examples.

    [:octicons-arrow-right-24: Python SDK](../sdk/index.md)

</div>
