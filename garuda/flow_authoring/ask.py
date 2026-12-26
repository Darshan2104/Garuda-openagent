"""Ask one of the user's roles for text, read-only (#1278).

The session gets a prompt and an empty temporary folder, never the project. On an external
harness it runs as a read-only flow step does: in the harness's Docker image when the user
configured one, otherwise in the read-only mode of Claude Code or Codex with every request
denied and, on Claude Code, its write and shell tools removed. The second tier is one a user
opts into for steps that read their workspace; here there is no workspace to read. A native
role gets no tools at all. The answer is returned as text and nothing in it is acted on.
"""

from __future__ import annotations

import shutil
import tempfile
from dataclasses import replace

DEADLINE_SEC = 900.0


class AskRefused(Exception):
    """The role cannot be asked, or gave no answer; the message is for the user."""


def unsupported(plan) -> str | None:
    """Why ``plan`` cannot be asked read-only, or ``None``."""
    from garuda.workspace.confined_acp import SEPARATED_MODES, readonly_tier

    if plan is None or plan.kind != "acp" or plan.runtime_id in SEPARATED_MODES \
            or readonly_tier(plan.harness, plan.runtime_id) == "docker":
        return None
    return (f"it runs on {plan.runtime_id}, which Garuda cannot hold to read-only without a "
            "Docker image")


async def ask(plan, prompt: str) -> str:
    """The role's answer to ``prompt``. Raises :class:`AskRefused`."""
    why = unsupported(plan)
    if why:
        raise AskRefused(why)
    folder = tempfile.mkdtemp(prefix="garuda-flow-new-")
    try:
        answer = await (_acp if plan.kind == "acp" else _native)(plan, prompt, folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if not answer.strip():
        raise AskRefused("it gave an empty answer")
    return answer


async def _acp(plan, prompt: str, folder: str) -> str:
    from garuda.acp.protocol import AcpError
    from garuda.interfaces.runtime_cli import run_acp_task
    from garuda.runtime.roles import RoleRefused
    from garuda.workspace.confined_acp import SEPARATED_METHOD, ConfinementRefused, readonly_tier
    from garuda.workspace.no_edits import deny_all

    separated = readonly_tier(plan.harness, plan.runtime_id) != "docker"
    harness = dict(plan.harness)
    if separated:
        harness["readonly_without_docker"] = SEPARATED_METHOD
    plan = replace(plan, permissions="readonly", harness_mode=None, approvals_allow=(),
                   consult_targets=(), instructions=None, harness=harness)
    try:
        summary = await run_acp_task(
            prompt, runtime_id=plan.runtime_id, workspace=folder, approval=deny_all,
            emit=lambda *_a: None, role_plan=plan, no_edits=True, deadline_sec=DEADLINE_SEC,
            **({"separated": True} if separated else {}))
    except (AcpError, RoleRefused, ConfinementRefused) as exc:
        raise AskRefused(_line(exc)) from exc
    if summary.get("status") != "completed":
        raise AskRefused(f"its turn ended with {summary.get('stop_reason') or 'no answer'}")
    return str(summary.get("reply") or "")


async def _native(plan, prompt: str, folder: str) -> str:
    from garuda.agents.setup import prepare_agent_run
    from garuda.agents.spec_api import AgentSpec
    from garuda.core.events import EventStore
    from garuda.interfaces.runner import run_agent_task
    from garuda.model.config import ConfigError
    from garuda.plugins.hooks import HookRegistry

    spec = AgentSpec.from_dict({
        "name": "flow-author", "description": "Writes one flow definition as text",
        "instructions": {"mode": "replace", "text":
                         "You write Garuda flow definitions. You have no tools. Answer with text."},
        "tools": {"preset": "none", "add": [], "subagents": [], "mcp": []},
        "permissions": {"mode": "readonly"},
        "memory": {"user": False, "project": [], "context_pack": False},
        "skills": {"include": []},
        "completion": {"verifier": False, "acceptance_contract": False},
    }, folder)
    binding = (plan.agent_spec.resolved().leaves.get("model.binding")
               if plan.agent_spec is not None and not plan.model_id else None)
    try:
        prepared = await prepare_agent_run(
            spec, workspace=folder, model=plan.model_id, model_binding=binding,
            permission_mode="readonly", reasoning_effort=plan.effort, no_collection=True,
            load_project_tools=False)
        config = prepared.config
        config.reply_ends_turn = True
        config.max_turns = 2
        config.deadline_sec = DEADLINE_SEC
        result = await run_agent_task(
            task=prompt, model=prepared.reasoning, agent=prepared.agent, tools=[],
            config=config, permissions=prepared.permissions, workspace=folder,
            events=EventStore(), hooks=HookRegistry(), mcp_manager=prepared.mcp_manager)
    except (ConfigError, OSError, ValueError) as exc:
        raise AskRefused(_line(exc)) from exc
    if not result.success:
        raise AskRefused(_line(result.final_message or "the model gave no answer"))
    return result.final_message or ""


def _line(error) -> str:
    from garuda.context.redact import redact_text

    return " ".join(redact_text(str(error))[0].split())[:600]
