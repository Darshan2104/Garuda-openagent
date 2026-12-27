# Garuda architecture context

Garuda is a coding-agent control plane. It owns a native agent loop over a provider-agnostic `Model` protocol, and an `AgentRuntime` layer above that loop lets it also supervise external coding harnesses through ACP.

The invariant is explicit ownership: a native Garuda runtime owns its model loop and tools, while an external runtime owns its own loop and native session. Garuda owns cross-runtime sessions, context packs, routing, repository diffs, verification, and normalized events.

Read [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) for the current runtime and [docs/roadmap/2026-08-acp-orchestration.md](../docs/roadmap/2026-08-acp-orchestration.md) for the plan it came from and what is delivered.
