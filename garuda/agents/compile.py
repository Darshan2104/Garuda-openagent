"""Every accepted agent-definition field has a typed owner (plan task H.12a, #160).

:func:`check` validates a resolved version 1 definition before activation —
numbers finite and in range, and the cross-field budgets that would otherwise
fail mid-run — and refuses a project (or narrower delegate) that turns off a
required gate. :func:`narrow_docker` applies a definition's Docker limits,
which can only narrow what the operator granted. Compilation itself is the
profile projection (``AgentProfile.to_agent_config``): it builds plain config
and never instantiates a model client, container or MCP server.

========================================  ====================================
Field                                     Owner
========================================  ====================================
``model.binding/effort/thinking_*``       ``resolve_model_bindings`` and the
                                          model spec's reasoning settings
``model.max_output_tokens``               ``AgentConfig.max_tokens``
``context.*``                             ``AgentConfig.max_context_tokens``,
                                          ``condenser``, ``proactive_summarize_
                                          threshold`` (either spelling),
                                          ``max_output_bytes``,
                                          reserves and margins
``limits.max_turns/deadline_sec``         ``AgentConfig.max_turns/deadline_sec``
``limits.repeat_failure_*``               ``AgentConfig.repeat_failure_*``
``limits.no_tool_stop_after``             ``AgentConfig.no_tool_stop_after``
``completion.mode/verifier/...``          ``apply_mode_preset`` (declared fields
                                          win), ``enable_verifier``,
                                          ``enable_acceptance_contract``
``workspace.kind/docker.*``               the authorized environment;
                                          ``docker.*`` only narrows it
========================================  ====================================
"""

from __future__ import annotations

from garuda.agents import spec

#: Postures whose completion gate requires the acceptance contract.
REQUIRES_CONTRACT = ("eval", "rigorous")


def _budget(path: str, message: str, source) -> spec.AgentSpecError:
    return spec.AgentSpecError("agent.invalid_budget", path, message, source=str(source or ""))


def check(agent) -> None:
    """Refuse an impossible budget or a project switching off a required gate."""
    from garuda.types import AgentConfig

    leaves = agent.leaves
    source = agent.source.path

    if leaves.get("memory.notes") == "propose":
        from garuda.context import notes
        from garuda.model.config import ConfigError

        try:
            notes.require_available()
        except ConfigError as exc:
            raise spec.AgentSpecError("agent.notes_unavailable", "memory.notes", str(exc), source=str(source or "")) from exc

    def get(path, default):
        return leaves.get(path, default)

    # An unset window is derived from the model at run time (context/window.py),
    # which is not known here; check it against the 128k fallback, as before.
    from garuda.context.window import DEFAULT_CONTEXT_TOKENS

    context = get("context.max_tokens", None) or DEFAULT_CONTEXT_TOKENS
    output = get("model.max_output_tokens", None)
    reserve = get("context.reserved_output_tokens", AgentConfig.reserved_output_tokens)
    margin = get("context.safety_margin_tokens", AgentConfig.context_safety_margin_tokens)
    if (output or reserve) + margin >= context:
        path = "model.max_output_tokens" if output else "context.reserved_output_tokens"
        raise _budget(path, f"the output reserve ({output or reserve}) plus the safety margin "
                            f"({margin}) must stay below context.max_tokens ({context})", source)
    # Either spelling of the summarize threshold; the merge keeps at most one.
    summarize_path = next((p for p in spec.SUMMARIZE_PATHS if p in leaves), None)
    summarize = leaves.get(summarize_path) if summarize_path else None
    if summarize is not None and summarize >= context:
        raise _budget(summarize_path,
                      f"{summarize} must be below context.max_tokens ({context})", source)
    low = get("context.min_tool_output_bytes", AgentConfig.min_output_bytes)
    high = get("context.max_tool_output_bytes", AgentConfig.max_output_bytes)
    if low > high:
        raise _budget("context.min_tool_output_bytes",
                      f"{low} is above context.max_tool_output_bytes ({high})", source)
    if get("limits.max_turns", 1) < 1:
        raise _budget("limits.max_turns", "must be at least 1", source)
    for path in ("limits.repeat_failure_steer_after", "limits.repeat_failure_block_after",
                 "limits.repeat_failure_stop_after", "limits.no_tool_stop_after"):
        if get(path, 0) < 0:
            raise _budget(path, "must be 0 (off) or more", source)
    required_gates(agent)


def required_gates(agent) -> None:
    """Refuse a project file that turns off a required completion gate.

    The verifier is always required; the acceptance contract is required by the
    eval and rigorous postures. A project file is repository content, so it may
    not switch either off, whatever its format: a legacy profile's
    ``enable_verifier: false`` is refused like a version 1 file's
    ``completion: {verifier: false}``. Provenance decides, so a project file
    extending a user agent that turned a gate off still runs, and a packaged
    agent (``garuda/consult``) keeps its own setting. A file named by path
    (``--agent-file``, ``agent check PATH``) is project content when it lies
    inside the workspace (``resolve.path_authority``), so the rule holds there too.
    """
    leaves = agent.leaves
    required = ["completion.verifier"]
    if leaves.get("completion.mode") in REQUIRES_CONTRACT:
        required.append("completion.acceptance_contract")
    for path in required:
        origin = agent.provenance.get(path)
        if leaves.get(path) is False and origin is not None and origin.authority == "project":
            # Name the key as the file spells it: a legacy profile says enable_verifier.
            key = path if agent.versioned else spec.FIELDS[path].profile
            raise spec.AgentSpecError("agent.required_gate", key, _gate_message(path),
                                      source=str(origin.path))


def _gate_message(path: str) -> str:
    """Why the gate holds, and how the user can still run the agent their way."""
    from garuda.agents.resolve import user_agents_dir

    skip = (" (--no-verifier skips the verifier for one run)"
            if path == "completion.verifier" else "")
    return ("a project definition (any file inside the workspace, even one passed by path) "
            f"cannot turn off a required completion gate; remove the key{skip}, or move the "
            f"file to your user agents directory ({user_agents_dir()}) to run it as your own")


def narrow_docker(config, profile) -> None:
    """Apply a definition's Docker limits only where they narrow the grant."""
    if profile.docker_network is False:
        config.docker_network = "none"
    if profile.docker_memory is not None:
        mine = spec.docker_size(profile.docker_memory)
        granted = spec.docker_size(config.docker_memory)
        # 0 would mean unlimited to Docker, so it can never narrow a grant; a
        # granted 0 is unlimited, so any real limit narrows it.
        if mine is not None and mine > 0 and (granted is None or granted <= 0 or mine < granted):
            config.docker_memory = str(profile.docker_memory)
    if profile.docker_cpus is not None:
        try:
            granted = float(config.docker_cpus) if config.docker_cpus is not None else None
        except ValueError:
            granted = None
        if granted is None or float(profile.docker_cpus) < granted:
            config.docker_cpus = f"{float(profile.docker_cpus):g}"
