# Blog: how Garuda works

Short explainers on how each part of Garuda works inside, one mechanism per post.

Garuda has two pillars. The native harness is Garuda's own agent loop: `garuda run` and `garuda chat` drive a model through tools, permissions, skills, MCP servers and recorded sessions. Multi-agent workflows are the second pillar: roles and flows in `garuda.yaml` run steps on external harnesses such as Claude Code and Codex over ACP, or on the native harness. The how-to pages explain how to use each feature. These posts explain what happens inside, in the order it happens, for a developer who has not read the code.

Each post starts with a one-sentence summary and a short "in brief" list, then walks through the mechanism step by step. It names the modules involved so you can follow up in the source, says why the design is the way it is, and links to the matching how-to page.

## The harness

- [How the native harness runs a task](native-harness-loop.md): prompt assembly, the turn loop, tool calls, completion and budgets.
- [How a tool call gets screened](permissions.md): rule sources, decision order, allow, ask and deny, and parked approvals.
- [How the harness manages context](context.md): what is in the window, bounded tool output, compaction, context packs and forks.
- [How tools, skills and MCP servers are loaded](tools-skills-mcp.md): the tool registry, skills loaded on demand, MCP tools and resources, hooks and reminders.
- [How sessions are recorded and resumed](sessions.md): the files on disk, events, resume, fork and background runs.
- [How workspaces isolate commands](workspaces.md): local, tmux, Docker, OS sandbox and worktrees with a checked merge.

## Workflows

- [How Garuda drives another harness over ACP](acp.md): process launch, sessions, prompts, event mapping, approvals and stop reasons.
- [How a flow runs, step by step](flow-engine.md): loading `garuda.yaml`, step launch, the journal and receipts, parallel groups, retries and resume.
- [How agents hand work to each other](handoff.md): artifacts, review packets, round briefs and fenced untrusted text.
- [How checked flows prove the result](checked-flows.md): owned workers, a closed process tree, evidence, checks and review bound to the exact candidate.
- [How one step runs for hours](long-steps.md): the turn loop, continue, rotate or pause, the silence watchdog and checkpoints.
- [How quota recovery works](quota-recovery.md): detecting a usage limit, waiting for the reset and the hourly tick that continues the flow.

## Around both

- [How the SDK maps onto the runtime](sdk.md): what `SoftwareAgent.run` and `Conversation` do underneath, natively or on another runtime.

## The long read

[Inside Garuda](https://darshan2104.github.io/Garuda-openagent/blog/) is a single long article that tours the whole system with animated diagrams. The posts here go one level deeper on each topic.
