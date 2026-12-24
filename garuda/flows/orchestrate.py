"""The ``orchestrate`` step (#1234): a lead agent splits a task across named agents.

**The switch, the roles and the refusals (#1235).**

- the user-level switch ``flows: {orchestrate: true}`` in the global
  ``settings.yaml`` (:func:`garuda.config.agent_home.global_settings_path`),
  never a project file: off by default; absent, invalid or unreadable is off
  (fail closed, with one warning). While it is off, a configuration with an
  ``orchestrate`` step is refused when it loads (``config.orchestrate_disabled``)
  and a flow with one is refused before it starts (``flow.orchestrate_disabled``);
- the role rule: the lead and every agent run on a harness (ACP) or native-loop
  (#1238) role; ``web: true`` on a native or read-only agent (it has no such
  approval) is refused when the configuration loads (by its configured ``harness``
  and ``permissions``) and again before the flow starts (by its resolved plan,
  ``flow.orchestrate_role_unsupported``);
- a read-only harness role (#1239) needs what a read-only step needs, or the flow is
  refused before it starts (``workspace.readonly_unenforced``): a confinement image,
  or ``readonly_without_docker: copy`` on Claude Code or Codex (the session is then
  *separated*: on the host in its throwaway copy, every request denied);
- the refusals of every run that cannot hold the step yet
  (``flow.orchestrate_unsupported``): owned runs other than checked CLI flows and
  dashboard flows, queued background runs, quota recovery continuations, and owned
  runs with ``approvals.confined_copies`` on or a lead or agent that is read-only on
  an external harness without a confinement image (:func:`owned_member`, #1253).

**Owned runs (#1242).** In a checked flow (``--check``) or a dashboard flow every
session is an owned worker whose closure is proved before its reply or copy is read:
:mod:`garuda.flows.orchestrate_owned`.

The step's configuration is parsed by ``garuda.config.garuda_yaml._orchestrate_step``:
every agent is ``{role, prompt, web}``, ``max_rounds`` task rounds of at most
``max_parallel`` tasks each, and outputs ``[summary]``.

**One attempt (#1236)**, :func:`run`:

1. Before the intent: the roles are resolved (:func:`session_plans`), the
   workspace's no-edits manifest is taken (``flow.workspace_uncheckable`` without
   one), an earlier attempt that may have written into the workspace refuses a new
   one (``flow.delegate_combine_recorded``) and the workspace is captured once,
   ``Base_0`` (:func:`garuda.flows.combine.capture_base`; it must be a Git
   repository within the snapshot limits, ``flow.delegate_workspace_unsupported``
   otherwise, as for an editing delegate step). Then the journal's ``intent``.
2. The **integration copy** ``I`` (:func:`garuda.flows.combine.worker_repository`
   of ``Base_0``) holds every accepted change; nothing reaches the workspace
   before the end.
3. **Lead turn** ``t`` (at most ``max_rounds + 1``): ``Base_t`` is captured from
   ``I``; a fresh session of the lead role runs in its own throwaway copy of
   ``Base_t`` with its role's own plan and permissions (no approved kinds: an
   ask its role's ``approvals.allow`` does not approve is denied and recorded).
   Its prompt (:func:`garuda.flows.prompting.assemble_orchestrator`) holds the
   task, the agents, the rules, its latest ``plan`` block, every task so far, the
   latest round's notes (older ones cut short), Garuda's diff of that round and
   what is left. It must end with exactly one ``tasks`` block (a JSON list of
   ``{id, task, agent, paths, inputs}``, :meth:`_Orchestration.parse_lead`) or
   ``summary`` block; the last turn only with a ``summary``. A reply Garuda
   cannot use gets one more fresh lead session with a ``[garuda]`` note naming
   the problem; still unusable, the step stops (``flow.tasks_invalid`` or
   ``flow.output_missing``) with nothing applied.
4. **Round** ``t``: every task (its id prefixed ``r<t>-``) runs at once, at most
   ``min(max_parallel, harnesses.<runtime>.max_parallel)`` per runtime, each in
   its own copy of ``Base_t`` with its agent role's own runtime, model,
   permissions and ``approvals.allow``; an agent with ``web: true`` also gets
   ACP tool kind ``fetch`` approved (:data:`garuda.flows.delegate.WORKER_KINDS`,
   public URLs and searches only). Its prompt
   (:func:`garuda.flows.prompting.assemble_agent`) carries its configured
   prompt, the task, the fenced notes of its ``inputs``, its paths and the
   ``notes`` format; a missing or malformed notes block gets the one repair turn
   (:func:`garuda.flows.long_step.turn_spec`). Each session gets the step's
   ``limits``. A done task's copy is checked against ``Base_t``
   (:func:`~garuda.flows.combine.verify_base`), captured
   (:func:`~garuda.flows.combine.capture_worker`) and scope-checked
   (:func:`~garuda.flows.combine.check_scope`: a change outside ``paths``, or any
   change in a ``paths: []`` task, fails it). A failed task is told to the lead;
   the run goes on. The accepted results are proved together
   (:func:`~garuda.flows.combine.prove_combination`) and applied to ``I`` only
   (:func:`~garuda.flows.combine.apply_combination`). A Claude usage limit
   pauses the step (``flow.quota_wait``); another runtime's usage limit fails
   that task. Two rounds in a row in which every task failed stop the step
   (``flow.orchestrate_stalled``).
5. **Finish** on a ``summary``: the workspace must be unchanged since step 1
   (``flow.no_edits_changed``: nothing applied). ``I`` is captured against
   ``Base_0``, checked against the union of every accepted task's ``paths``,
   proved and applied to the workspace once
   (:func:`~garuda.flows.combine.apply_combination`, which refuses, applying
   nothing, when the workspace moved since ``Base_0``). The ``combine: applying``
   progress record comes first, so a crash during the apply leaves an attempt
   recovery never proves (:func:`garuda.flows.interruption.attempt_proof`) and
   never replays. The summary is the step's ``summary`` output, printed by ``flow
   run`` (:func:`summary_lines`).
6. **Cleanup** on every exit (receipt, stop, error, Ctrl-C): every copy, ``I``
   and every base repository are deleted; the tasks' patches stay with the flow's
   session, for a resume and for inspection.

**Records (#1237).** The progress file (``progress/<step>-<attempt>.delegate.jsonl``,
append-only, each record synced to disk) holds the attempt's ``start`` (its context
digest and the attempt it reuses), every ``copy`` it made, every lead turn
(``lead``: the decision with its tasks, or why there is none), every task as it
settles (``task``: who ran it on what, its status, changed files, the digests of its
notes and patch), every ``round`` (``settled``, ``stalled`` or ``refused``) and the
``combine`` records. A decision is recorded before its tasks start; a done task's
patch is stored (``<flow>/orchestrate/<step>-<attempt>/round-<t>/<id>.patch``), then
recorded, before the round uses it. One journal ``intent`` and one ``receipt`` per
attempt; an interrupted attempt's receipt gets its rounds from these records
(:func:`recovered_fields`).

**Resume (#1237).** A new attempt after a settled stop reuses the latest earlier
attempt's settled turns when that one was not withdrawn and ran in the same context
(:meth:`_Orchestration.context_digest`: task, inputs, lead, agents, role plans,
``Base_0``'s tree; not ``max_rounds``, ``max_parallel`` or ``limits``). ``I`` starts
from ``Base_0`` again and every round is replayed through the live round's own path:
a done task is reused only when its notes and patch match their digests, the patch
proves again against this attempt's ``Base_t``
(:func:`~garuda.flows.combine.restore_worker`) and stays inside the task's
``paths``; then the round is proved and applied to ``I`` as a live one. The first
turn or task that cannot be reused runs, and nothing recorded after it is reused.
Failed tasks of a reused round stay failed (the lead is told); tasks a usage limit or
an interruption cut off run again. A lead turn that failed or gave no usable reply
runs again, and so does the lead turn of a round that could not be combined. After a
stall the last round's tasks run again and the count of failed rounds starts over.
An attempt with a ``combine: applying`` or ``applied`` record is never replayed, and
one a killed process left without a receipt is quarantined.

**Sessions.** At most :data:`garuda.config.garuda_yaml.DELEGATE_MAX_SESSIONS` sessions
count per attempt: every lead session and task, a reused one as when it ran, and a
tasks block that would leave too few for the remaining lead turns is refused. A
session whose work was lost (a usage limit, a failure, an interruption) does not
count in the next attempt, so a resume has the room the stopped attempt had. All
attempts of the step together start at most :data:`ATTEMPTS_FACTOR` times that cap
(``flow.orchestrate_sessions_spent``), so resuming never goes on forever.

**Review (#1240).** With ``review: {by}`` the engine runs one attempt per review round,
each on top of the work the last one applied; everything above about "the step" and
its attempts then holds within one review round
(:mod:`garuda.flows.orchestrate_review`).

Separation, not confinement: a session runs on the host
with its role's permissions; Garuda detects writes to the workspace, the base
repositories and the integration copy, not elsewhere.

**Native-loop roles (#1238)**, in any role beside ACP ones
(:mod:`garuda.flows.orchestrate_native`): always a deadline and no repair turn; the
lead replies through ``submit_tasks`` or ``submit_summary``, validated by the same
:meth:`_Orchestration.parse_lead` with the same one fresh retry, and a plain reply
on its last turn is the summary; an agent that finishes without a ``notes`` block
gets notes built from its ``task_complete`` summary and the files Garuda measured;
bytecode and tool caches never count as its work. The project's MCP servers run in
the session's copy, under the flow workspace's grant and only while the copy holds
exactly what was granted (:mod:`garuda.mcp.trust`). Native ``bash``, ``grep``,
``glob`` and ``ls`` are not confined to the copy; a write that reaches the workspace
stops the final apply.

**Read-only roles (#1239)** may lead and take tasks with ``paths: []``. The lead's table
of agents marks them, and a task that gives one ``paths`` makes the reply invalid (one
fresh retry). A read-only lead cannot run tests. The workspace is compared after the last
session even when there is nothing to apply. A native one runs in Garuda's ``readonly``
mode: permission rules over the built-in tools, not a sandbox. An MCP tool or a project's
own tool can still write; the scope check finds that in the copy and the comparison in
the workspace, and nothing finds it elsewhere.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from garuda.flows import orchestrate_native as native
from garuda.flows.orchestrate_owned import OwnedSessions

logger = logging.getLogger(__name__)

#: The key of the global ``flows`` entry this module validates (it is in
#: :data:`~garuda.config.agent_home.FLOWS_SETTING_KEYS`).
SETTING = "orchestrate"
SWITCH = "`flows: {orchestrate: true}` in your user-level settings.yaml"
CONFIG_DISABLED = "config.orchestrate_disabled"
DISABLED_STOP = "flow.orchestrate_disabled"
DISABLED_MESSAGE = (f"orchestrate steps are off; set {SWITCH} (~/.agent/settings.yaml, never a "
                    "project file) to use them")
UNSUPPORTED_STOP = "flow.orchestrate_unsupported"
ROLE_STOP = "flow.orchestrate_role_unsupported"
#: Two rounds in a row in which every task failed.
STALLED_STOP = "flow.orchestrate_stalled"
#: The receipt warning when the lead's last turn gave no usable summary and Garuda kept
#: the accepted work under a summary it wrote (the task table).
SUMMARY_WARNING = "flow.orchestrate_lead_no_summary"
#: Every attempt of the step together started its last allowed session (#1237).
SESSIONS_STOP = "flow.orchestrate_sessions_spent"
#: How many times one attempt's session cap all attempts of the step may start together.
ATTEMPTS_FACTOR = 3
#: The most a task's changed paths may take in its progress record, in characters of
#: JSON; a task that changed more is not reused by a resume (it runs again).
_PATHS_RECORDED = 60_000
#: The same rule and code as an editing delegate step: the workspace cannot be copied.
WORKSPACE_STOP = "flow.delegate_workspace_unsupported"
#: An earlier attempt of the step may have written into the workspace.
COMBINE_RECORDED = "flow.delegate_combine_recorded"
#: Earlier tasks a task's ``inputs`` may name.
MAX_INPUTS = 6
#: The id of the integration copy's result in the final combine.
FINAL_TASK = "orchestrate"
#: A task id as Garuda records it: the round, then the lead's id.
_TASK_REF = re.compile(r"r[1-9][0-9]?-[a-z0-9][a-z0-9-]{0,31}")
#: A copy's directory name under ``<flow>/copies/``: 32 random hex digits.
_COPY_NAME = re.compile(r"[0-9a-f]{32}")
#: The bounds of a round's diff kept for the lead, and of changed files listed per task.
_DIFF_KEEP = 64_000
_LISTED = 50


def _max_sessions() -> int:
    from garuda.config.garuda_yaml import DELEGATE_MAX_SESSIONS

    return DELEGATE_MAX_SESSIONS


#: Sessions an attempt may run (tests lower it); None means the configuration's cap.
MAX_SESSIONS: int | None = None


def parse_settings(raw) -> bool:
    """Validate the ``flows`` entry's ``orchestrate`` key; raises ValueError when invalid."""
    from garuda.config.agent_home import FLOWS_SETTING_KEYS

    if raw is None:
        return False
    if not isinstance(raw, dict):
        raise ValueError("flows must be a mapping, for example {orchestrate: true}")
    unknown = sorted(str(k) for k in raw if k not in FLOWS_SETTING_KEYS)
    if unknown:
        known = ", ".join(sorted(FLOWS_SETTING_KEYS))
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; known keys are {known}")
    value = raw.get(SETTING, False)
    if not isinstance(value, bool):
        raise ValueError("orchestrate must be true or false")
    return value is True


def enabled() -> bool:
    """Whether ``flows.orchestrate`` is on in the user-level settings. Invalid is off."""
    from garuda.flows import branching

    try:
        return parse_settings(branching._read_raw())
    except Exception as exc:  # noqa: BLE001 - an invalid setting is off, never a crash
        logger.warning("flows: ignored an invalid flows.orchestrate setting: %s", str(exc)[:200])
        return False


def is_orchestrate(step) -> bool:
    return isinstance(step, dict) and "orchestrate" in step


def step_roles(step: dict) -> list[str]:
    """The lead's role, then every agent's role, without repeats."""
    spec = step.get("orchestrate") if isinstance(step.get("orchestrate"), dict) else {}
    names = [spec.get("lead")]
    agents = spec.get("agents") if isinstance(spec.get("agents"), dict) else {}
    names += [agent.get("role") for agent in agents.values() if isinstance(agent, dict)]
    out: list[str] = []
    for name in names:
        if isinstance(name, str) and name and name not in out:
            out.append(name)
    return out


def parts(step: dict) -> list[tuple[str, str]]:
    """``(part, role)`` for the lead and each agent: ``("lead", ROLE)``, ``("agent NAME", ROLE)``."""
    spec = step["orchestrate"]
    return [("lead", spec["lead"])] + [(f"agent {name}", agent["role"])
                                       for name, agent in spec["agents"].items()]


def part_web(step: dict, part: str) -> bool:
    """Whether a :func:`parts` part is an agent with ``web: true``."""
    kind, _, name = part.partition(" ")
    return kind == "agent" and step["orchestrate"]["agents"][name].get("web") is True


def configured_role_problem(role: dict, *, web: bool = False) -> str | None:
    """Why a configured role cannot lead or be an agent, from ``garuda.yaml`` alone, or None.

    The same rule as :func:`plan_problem`, from what the configuration says:
    ``web: true`` (``web``) on the built-in native loop (``harness: native``) or on a
    read-only role. A runtime whose kind only its manifest knows is checked
    again, by its plan, before the flow starts.
    """
    from garuda.runtime.registry import BUILTIN_NATIVE_ID

    if web and role.get("harness") == BUILTIN_NATIVE_ID:
        return _NATIVE_WEB
    if web and (role.get("permissions") == "readonly" or role.get("write_policy") == "no-edits"):
        return _READ_ONLY_WEB
    return None


_NATIVE = ("runs on the native loop without a resolved role plan, so Garuda cannot tell its "
           "model, permissions or limits; name the role's harness in garuda.yaml")
_NATIVE_WEB = ("runs on the native loop, where web: true has no effect (it approves an external "
               "harness's web requests); remove web: true, and give the role's agent definition "
               "the web tools it needs")
_READ_ONLY_WEB = ("is read-only (permissions: readonly or write_policy: no-edits), where web: true "
                  "has no effect (every request of a read-only session is denied); remove web: "
                  "true, or give the agent a role that is not read-only")


def read_only(plan) -> bool:
    """Whether a resolved role changes no file (#1239): it may lead, and its tasks have
    ``paths: []``. A native role that sets no permissions has its agent definition's."""
    if plan is None:
        return False
    mode = plan.permissions
    if mode is None and native.is_native(plan) and plan.agent_spec is not None:
        mode = plan.agent_spec.resolved().leaves.get("permissions.mode")
    return plan.write_policy == "no-edits" or mode == "readonly"


def needs_container(plan) -> bool:
    """Whether a session of this resolved role runs in Docker in an owned run (#1253): a
    read-only one on an external harness."""
    return plan is not None and plan.kind == "acp" and read_only(plan)


def plan_problem(plan, spec: dict, *, web: bool = False) -> str | None:
    """Why a resolved role plan cannot lead or be an agent (``web``: with ``web: true``),
    or None."""
    if plan is None:
        return _NATIVE
    if web and native.is_native(plan):
        return _NATIVE_WEB
    if web and (read_only(plan) or spec.get("write_policy") == "no-edits"):
        return _READ_ONLY_WEB
    return None


def _check_read_only(runner, step: dict, part: str, role: str, plan) -> None:
    """Refuse a read-only harness role nothing here can keep read-only (#1239), with the
    engine's own check and code (``workspace.readonly_unenforced``) and both ways to
    fix it. A native role needs neither: Garuda's permission rules deny its writes."""
    from garuda.flows.engine import FlowStopped
    from garuda.workspace.confined_acp import SEPARATED_MODES

    try:
        runner._check_confinement_image(step, plan, no_edits=False)
    except FlowStopped as exc:
        name = plan.runtime_id
        opt_in = (f"set harnesses.{name}.readonly_without_docker: copy to run it on a "
                  "throwaway copy without Docker" if name in SEPARATED_MODES else
                  f"give the role a harness that readonly_without_docker: copy supports "
                  f"({' or '.join(SEPARATED_MODES)}; {name} is not one)")
        raise FlowStopped(exc.code, f"the {part} role {role} is read-only and nothing keeps "
                          f"{name} from writing: configure harnesses.{name}.confinement.image (a "
                          f"Docker image with {name} logged in), or {opt_in}, in your user "
                          "garuda.yaml", step=step["id"]) from exc


def session_plans(runner, step: dict) -> dict[str, object]:
    """``{role: plan}`` for the lead and every agent role, as their sessions would run.

    Refuses a role that cannot run here (:func:`plan_problem`) before anything
    launches (``flow.orchestrate_role_unsupported``), and a read-only one whose harness
    has neither a confinement image nor the opt-in tier without Docker
    (``workspace.readonly_unenforced``).
    """
    from garuda.flows.engine import FlowStopped

    plans: dict[str, object] = {}
    for part, role in parts(step):
        web = part_web(step, part)
        if role in plans and not web:
            continue
        plan = plans[role] if role in plans else runner._role_plan(role, step=step["id"])
        spec = runner.resolved.config.get("roles", {}).get(role, {})
        why = plan_problem(plan, spec, web=web)
        if why:
            raise FlowStopped(ROLE_STOP, f"the {part} role {role} {why}", step=step["id"])
        if runner.require_owned:
            why = owned_member_problem(plan, spec)
            if why:
                raise FlowStopped(UNSUPPORTED_STOP, OWNED_MEMBER_MESSAGE.format(
                    step=step["id"], part=part, role=role, why=why[0], fix=why[1],
                    how=f"run `garuda flow run {runner.name}` from a terminal without --check"),
                    step=step["id"])
        _check_read_only(runner, step, part, role, plan)
        plans[role] = plan
    return plans


#: ``approvals.confined_copies`` locks an owned editing delegate step's sessions to their
#: copies (#1183); that lock is not wired for this step, so it is never silently dropped.
CONFINED_MESSAGE = ("step {step} is an orchestrate step, whose agents cannot be locked to their "
                    "copies yet, and approvals.confined_copies is on for owned runs; set it to "
                    "false in your user garuda.yaml, or {how}")


OWNED_MEMBER_MESSAGE = ("step {step} is an orchestrate step whose {part} role {role} {why}; "
                        "{fix}, or {how}")
#: A read-only external harness role (#1239) runs in an owned run only in Docker, where its
#: containers are proved gone (#1253). The tier without Docker is never allowed there. A
#: native one runs: its writes are denied by Garuda's own rules (#1247).
_READ_ONLY_OWNED = ("is read-only on an external harness without a Docker confinement image, "
                    "which checked (--check) and dashboard runs need "
                    "(readonly_without_docker: copy does not apply there)",
                    "set harnesses.{harness}.confinement.image in your user garuda.yaml, or give "
                    "the role permissions that may edit its own copy (a task that changes "
                    "nothing has paths: []) or harness: native")


def owned_member_problem(plan, spec: dict, harnesses: dict | None = None) -> tuple[str, str] | None:
    """``(why, fix)`` when an owned run cannot hold this lead or agent role, from its
    resolved ``plan`` or, without one, its configuration (``spec`` and the configured
    ``harnesses``); else None."""
    from garuda.runtime.registry import BUILTIN_NATIVE_ID
    from garuda.workspace.confined_acp import Confinement

    if native.is_native(plan) or (plan is None and spec.get("harness") == BUILTIN_NATIVE_ID):
        return None
    if not (read_only(plan) or spec.get("write_policy") == "no-edits"
            or (plan is None and spec.get("permissions") == "readonly")):
        return None
    name = spec.get("harness")
    harness = (harnesses or {}).get(name) if plan is None else getattr(plan, "harness", None)
    if Confinement.from_config(harness) is not None:
        return None
    why, fix = _READ_ONLY_OWNED
    return why, fix.format(harness=name or getattr(plan, "runtime_id", None) or "<id>")


def owned_member(step: dict, config: dict | None, plans=None) -> tuple[str, str, str, str] | None:
    """``(part, role, why, fix)`` of the first lead or agent an owned run cannot hold, by
    its already resolved plan (``plans``: ``{role: plan}``) or its configuration; None
    without one. A role only its later resolution shows is refused by
    :func:`session_plans`."""
    roles = (config or {}).get("roles") or {}
    for part, role in parts(step):
        found = owned_member_problem((plans or {}).get(role), roles.get(role) or {},
                                     (config or {}).get("harnesses"))
        if found is not None:
            return part, role, *found
    return None


def run_refusal(runner) -> tuple[str, str] | None:
    """``(code, message)`` refusing a flow with an orchestrate step in this run, or None.

    Every run kind the step cannot run in yet, then the switch. Read from the
    runner's own fields and configuration only, so every gate asks the same question.
    Besides a plain ``garuda flow run`` two owned runs hold the step (#1242), each
    session an owned worker: a checked CLI flow and a dashboard flow, checked or not.
    """
    from garuda.config.garuda_yaml import confined_copies_enabled

    step = next((s for s in runner.steps if is_orchestrate(s)), None)
    if step is None:
        return None
    how = f"run `garuda flow run {runner.name}` from a terminal without --check"
    checked_cli = runner.verification_cli_checks is not None and runner.operation_binding is None
    if runner.verification_request is not None and not (checked_cli or runner.owned_flow):
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which a checked "
                                  "flow (--check) runs only from `garuda flow run --check` or "
                                  f"the dashboard; {how}")
    if (runner.require_owned and not (checked_cli or runner.owned_flow)) \
            or runner.background_admission is not None or runner.launch_kind != "flow":
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which an owned, "
                                  f"queued or background run cannot run yet; {how}")
    if runner.quota_recovery is not None:
        return UNSUPPORTED_STOP, (f"step {step['id']} is an orchestrate step, which quota "
                                  f"recovery cannot continue yet; {how}")
    if runner.require_owned and confined_copies_enabled(runner.resolved.config):
        return UNSUPPORTED_STOP, CONFINED_MESSAGE.format(step=step["id"], how=how)
    if runner.require_owned:
        found = owned_member(step, runner.resolved.config, runner.prepared_roles)
        if found is not None:
            part, role, why, fix = found
            return UNSUPPORTED_STOP, OWNED_MEMBER_MESSAGE.format(
                step=step["id"], part=part, role=role, why=why, fix=fix, how=how)
    if not enabled():
        return DISABLED_STOP, DISABLED_MESSAGE
    return None


# --- tasks ---------------------------------------------------------------------------------


def _show(value) -> str:
    """Text the lead wrote, as one quoted, bounded token for a ``[garuda]`` note."""
    shown = json.dumps(str(value), ensure_ascii=True)
    return shown if len(shown) <= 60 else shown[:57] + '..."'


def _read_inputs(value) -> tuple[list[str] | None, str | None]:
    """A task's ``inputs``: a JSON list of at most :data:`MAX_INPUTS` task ids as the
    task list shows them (``r1-scan``), without repeats. Which tasks they name is
    checked against the run (:meth:`_Orchestration.check_inputs`)."""
    if not isinstance(value, list):
        return None, "has inputs that are not a JSON list of task ids"
    if len(value) > MAX_INPUTS:
        return None, f"has {len(value)} inputs; at most {MAX_INPUTS}"
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not _TASK_REF.fullmatch(item):
            return None, (f"has the inputs entry {_show(item)}: give the id of an earlier task "
                          "as the task list shows it, such as \"r1-scan\"")
        if item in out:
            return None, f"names the input {_show(item)} twice"
        out.append(item)
    return out, None


def task_schema(agents) -> Any:
    """The keys of one task in an orchestrate step's ``tasks`` block: ``id``, ``task``
    (at most :data:`garuda.flows.delegate.OBJECTIVE_MAX` characters), ``agent`` (one
    of ``agents``), ``paths`` (:func:`garuda.flows.combine.read_paths`) and ``inputs``
    (:func:`_read_inputs`); the edit paths of one block may not overlap
    (:func:`garuda.flows.combine.scope_overlap`)."""
    from garuda.flows import combine, delegate

    names = tuple(agents)

    def read_agent(value):
        if isinstance(value, str) and value in names:
            return value, None
        return None, (f"names the agent {_show(value)}, which this step does not have; its "
                      f"agents are {', '.join(names)}")

    return delegate.TaskSchema(
        ("id", "task", "agent", "paths", "inputs"),
        readers={"agent": read_agent, "paths": combine.read_paths, "inputs": _read_inputs},
        check_list=combine.scope_overlap, objective="task",
        chars_per_task=2 * (32 + delegate.OBJECTIVE_MAX + 2 * 64
                            + combine.MAX_TASK_PATHS * (combine.PATH_MAX + 4)
                            + MAX_INPUTS * 40 + 200))


@dataclass(frozen=True)
class ReplyRules:
    """What one lead turn's reply may say, as plain values, so an owned native lead's
    worker checks a submitted reply with the parent's own rules (#1247). The parent parses
    the reply again: what a worker says it accepted decides nothing."""

    turn: int
    last: bool
    #: How many tasks the round may have.
    room: int
    agents: tuple[str, ...]
    #: The agents that can change no file (#1239).
    read_only: tuple[str, ...]
    #: ``{id: status}`` of every task so far.
    earlier: dict

    def record(self) -> dict:
        return {"turn": self.turn, "last": self.last, "room": self.room,
                "agents": list(self.agents), "read_only": list(self.read_only),
                "earlier": dict(self.earlier)}

    @classmethod
    def from_record(cls, value: dict) -> "ReplyRules":
        return cls(**{**value, "agents": tuple(value["agents"]),
                      "read_only": tuple(value["read_only"])})

    def check_read_only(self, tasks: list[dict]) -> str | None:
        """No task gives a read-only agent ``paths`` to change (#1239)."""
        for number, task in enumerate(tasks, 1):
            if task["paths"] and task["agent"] in self.read_only:
                return (f"task {number} gives paths to the agent {_show(task['agent'])}, which is "
                        "read-only and can change no file: its paths must be [] (give work that "
                        "changes files to an agent that is not read-only)")
        return None

    @staticmethod
    def check_inputs(tasks: list[dict], earlier: dict) -> str | None:
        """Every task's ``inputs`` name tasks of earlier rounds that finished (``done``)."""
        for number, task in enumerate(tasks, 1):
            for ref in task["inputs"]:
                if ref not in earlier:
                    return (f"task {number} names the input {_show(ref)}, which is no earlier "
                            "task of this step (inputs name earlier tasks as the task list shows "
                            "them; tasks of the same round run at the same time)")
                if earlier[ref] != "done":
                    return (f"task {number} names the input {_show(ref)}, which did not finish "
                            f"({earlier[ref]}); only a done task's notes can be passed on")
        return None

    def parse(self, reply: str, *, plain: bool = False,
              ) -> tuple[dict | None, tuple[str, str] | None]:
        """:meth:`_Orchestration.parse_lead`, for this turn."""
        from garuda.config.garuda_yaml import ARTIFACTS
        from garuda.context.redact import redact_text
        from garuda.flows import artifacts as art
        from garuda.flows.delegate import OUTPUT_STOP, TASKS_STOP, _encodable, validate_tasks

        last, room, turn = self.last, self.room, self.turn
        try:
            found = art.extract(reply, types=ARTIFACTS + ("tasks",))
        except art.ArtifactError as exc:
            return None, (exc.code, "its artifact blocks are malformed (a stray or unclosed "
                          "<garuda-artifact> tag)")
        if plain and not found and reply.strip():
            found["summary"] = reply.strip()
        tasks, summary = found.get("tasks"), found.get("summary")
        expected = OUTPUT_STOP if last else TASKS_STOP
        for kind in ("plan", "tasks", "summary"):
            if found.get(kind) is not None and not _encodable(found[kind]):
                return None, (TASKS_STOP if kind == "tasks" else expected,
                              f"its {kind} block has text that is not valid Unicode "
                              "(a lone surrogate)")
        if tasks is not None and summary is not None:
            return None, (expected, "it has both a tasks block and a summary block; give "
                          "exactly one")
        if tasks is None and summary is None:
            return None, (OUTPUT_STOP, "it has neither a tasks block nor a summary block")
        if tasks is not None and (last or room < 1):
            return None, (OUTPUT_STOP, "this is the last turn: give a summary block, not a "
                          "tasks block; no more agents can run" if last else
                          "no session is left for another round: give a summary block, not a "
                          "tasks block")
        decision: dict[str, Any] = {"plan": found.get("plan")}
        if tasks is not None:
            valid, why = validate_tasks(tasks, room, task_schema(self.agents))
            if why is None:
                why = self.check_inputs(valid, self.earlier) or self.check_read_only(valid)
            if why:
                return None, (TASKS_STOP, why)
            for task in valid:
                task["id"] = f"r{turn}-{task['id']}"
            decision.update(decision="tasks", tasks=valid)
        else:
            size = len(summary) if len(summary) > 4 * art.MAX_ARTIFACT_CHARS \
                else len(redact_text(summary)[0])
            if size > art.MAX_ARTIFACT_CHARS:
                return None, ("flow.artifact_too_large", f"its summary block is {size} "
                              f"characters (at most {art.MAX_ARTIFACT_CHARS})")
            decision.update(decision="summary", summary=summary)
        return decision, None


def _cover(prefixes) -> list[str]:
    """The fewest of ``prefixes`` that contain all of them (in order of first use)."""
    from garuda.flows import combine

    kept: list[str] = []
    for path in sorted(dict.fromkeys(prefixes), key=lambda p: (len(p), p)):
        if not any(combine._inside(path, other) for other in kept):
            kept.append(path)
    return kept


def _check_union(result, prefixes, *, task: str = FINAL_TASK) -> None:
    """:func:`garuda.flows.combine.check_scope` over the union of every accepted task's
    ``paths``, which may be more than one task may name."""
    from garuda.flows import combine

    metadata = [p for p in result.paths
                if combine._path_key(p.rsplit("/", 1)[-1]) in combine.METADATA_NAMES]
    if metadata:
        raise combine.CombineRefused(combine.METADATA_PATH, f"the work changed "
                                     f"{combine._show(metadata[0])}; no task may change "
                                     ".gitignore, .gitattributes or .gitmodules", task=task)
    if result.links:
        raise combine.CombineRefused(combine.LINK_ENTRY, "the work changed the symlink or "
                                     f"submodule {combine._show(result.links[0])}", task=task)
    outside = [p for p in result.paths if not any(combine._inside(p, prefix)
                                                  for prefix in prefixes)]
    if outside:
        more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
        raise combine.CombineRefused(combine.OUT_OF_SCOPE, f"the integration copy changed "
                                     f"{combine._show(outside[0])}{more} outside every accepted "
                                     "task's paths", task=task)


def _stopped(code: str, message: str, step: str, cause: dict | None = None):
    from garuda.flows.engine import FlowStopped

    return FlowStopped(code, message, step=step, cause=cause)


def _approved_commands(plan) -> tuple[str, ...]:
    """The ``approvals.allow`` patterns that apply to ``plan``'s sessions here. None on
    the native loop: they are for a harness's requests, and Garuda's own permission rules
    decide there and answer a refused call with the reason."""
    from garuda.runtime.roles import step_allow_list

    return () if native.is_native(plan) else step_allow_list(plan)


def _silence_record(limits, plans) -> dict:
    """The start record's silence limits (#1252): those every external harness session of
    the step gets, for ``flow show``. The native loop has no silence watchdog."""
    if limits is None or all(native.is_native(plan) for plan in plans.values()):
        return {}
    found = {key: value for key, value in (("silence_sec", limits.silence_sec),
                                           ("tool_silence_sec", limits.tool_silence_sec))
             if value}
    if not found:
        return {}
    return {"silence": {**found, "external_only": any(native.is_native(plan)
                                                      for plan in plans.values())}}


def _retry(lead: dict) -> dict:
    """A retried lead turn's recorded reason, for the next record (#1252)."""
    why = lead.get("retry_reason")
    return {"retry_reason": why} if isinstance(why, str) and why else {}


def _why_retried(problem: str) -> str:
    """Why a lead's reply was refused, for the records: redacted, one line, bounded."""
    from garuda.context.redact import redact_text

    return " ".join(redact_text(str(problem))[0].split())[:300]


# --- one attempt ---------------------------------------------------------------------------


class _Orchestration(OwnedSessions):
    """One attempt of an orchestrate step (not a :class:`garuda.flows.delegate._Delegate`,
    which assumes one worker role; its module-level helpers are reused). In an owned run
    every session is an owned worker (:class:`garuda.flows.orchestrate_owned.OwnedSessions`)."""

    def __init__(self, runner, step: dict, done: list[dict], *, attempt: int, plans: dict):
        from garuda.flows.engine import step_limits

        self.runner = runner
        self.step = step
        self.step_id = step["id"]
        self.done = done
        self.attempt = attempt
        self.settings = step["orchestrate"]
        self.agents: dict[str, dict] = self.settings["agents"]
        self.plans = plans
        self.lead_plan = plans[self.settings["lead"]]
        self.max_rounds = self.settings["max_rounds"]
        self.max_turns = self.max_rounds + 1
        self.max_parallel = self.settings["max_parallel"]
        self.cap = MAX_SESSIONS if MAX_SESSIONS is not None else _max_sessions()
        self.limits = step_limits(runner.flow, step, protections=runner.protections)
        from garuda.flows.delegate import progress_path

        self.progress = progress_path(runner.dir, step["id"], attempt)
        #: The attempt's own directory: base repositories and the rounds' patches.
        self.root = runner.dir / "orchestrate" / f"{step['id']}-{attempt}"
        #: Each session's copy and the integration copy: ``<flow>/copies/<32 hex>/work``.
        self.copies_root = runner.dir / "copies"
        self.copies: dict[str, Path] = {}
        self.base0 = None
        #: The cache files the workspace's own index tracks: a change to one counts (#1250).
        self.tracked_caches: frozenset[str] = frozenset()
        self.integration: Path | None = None
        self.inputs: list = []
        self.attached: dict = {}
        self.version: str | None = None
        self.sessions = 0
        self.plan_ref: dict | None = None
        self.summary_ref: dict | None = None
        #: Every task so far, in the order issued (Garuda's record of it).
        self.ledger: list[dict] = []
        self.round_diff: str | None = None
        self.accepted_paths: list[str] = []
        self.failed_rounds = 0
        self.rounds: list[dict] = []
        self.final: dict | None = None
        self.members: list[dict] = []
        self.outcomes: list = []
        self.first_prompt: tuple[str, list] | None = None
        self.combine_record: dict | None = None
        #: Set when Garuda wrote the summary (the lead's last turn gave none).
        self.warning: dict | None = None
        #: The earlier attempt this one reuses (None: nothing), its settled turns
        #: (``{turn: {"lead", "tasks", "round"}}``), what was reused, and whether
        #: anything ran here yet: from then on nothing recorded is reused (#1237).
        self.reuse_from: int | None = None
        self.history: dict[int, dict] = {}
        self.reused = {"turns": 0, "tasks": 0, "sessions": 0}
        self.live = False
        #: Sessions started here and by the step's earlier attempts.
        self.started = 0
        self.started_earlier = 0
        #: The review round this attempt runs (1 without ``review``), and what the
        #: reviewer asked for (:mod:`garuda.flows.orchestrate_review`, #1240).
        self.review_round = 1
        self.findings = None
        #: A reviewed attempt's own session record, until :meth:`finish_session` settles it.
        self.session_id: str | None = None
        self._session_open = True
        self.init_owned(runner)

    # -- records -----------------------------------------------------------------------

    def record(self, entry: dict) -> None:
        from garuda.flows.engine import _append, _now

        self.progress.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _append(self.progress, {**entry, "at": _now()})

    async def _record(self, entry: dict) -> None:
        from garuda.flows.engine import _settled_sync

        await _settled_sync(self.record, entry)

    async def _record_settled(self, entry: dict) -> None:
        """A record on the way to a settled outcome: a failure to write it is not raised."""
        from garuda.flows.delegate import _reraise_cancellation

        try:
            await self._record(entry)
        except Exception:  # noqa: BLE001
            _reraise_cancellation()

    def finish_session(self, success: bool) -> None:
        """Settle a reviewed attempt's own session record, once (#1240); never raises."""
        from garuda.flows.delegate_edit import _finish_session

        if self.session_id is not None and self._session_open:
            self._session_open = False
            _finish_session(self.runner, self.session_id, success)

    def _load(self, ref: dict) -> str:
        from garuda.flows import artifacts as art

        return art.load(self.runner.dir, art.ArtifactRef.from_dict(ref),
                        workspace_version=self.version)

    def earlier_combine(self, review_round: dict | None = None) -> int | None:
        """The latest earlier attempt whose work may be in the workspace and that this
        attempt may not follow, or None. Only the next review round may follow an
        attempt that applied its work (#1240)."""
        from garuda.flows import orchestrate_review

        return orchestrate_review.earlier_combine(self.runner, self.step_id, self.attempt,
                                                  review_round)

    # -- resume (#1237) ----------------------------------------------------------------

    def context_digest(self) -> str:
        """What an earlier attempt's turns depend on: the lead and the agents (roles,
        prompts, ``web``), the step's prompt, every role's plan, the task, the inputs
        and ``Base_0``'s tree. Not ``max_rounds``, ``max_parallel`` or ``limits``:
        raising one keeps the finished rounds."""
        plans = {role: [plan.runtime_id, plan.kind, plan.model_id, plan.effort,
                        plan.permissions, plan.write_policy, plan.profile, plan.harness_mode,
                        plan.agent_digest, list(plan.approvals_allow),
                        # A session is recorded with the read-only tier it ran in (#1239).
                        *(["separated"] if self.separated(plan) else
                          ["docker"] if self.owned and needs_container(plan) else [])]
                 for role, plan in self.plans.items()}
        return "sha256:" + hashlib.sha256(json.dumps({
            "lead": self.settings["lead"], "agents": self.agents,
            "prompt": self.step.get("prompt"), "roles": plans, "task": self.runner.task,
            "inputs": [[ref.type, ref.digest] for ref, _ in self.inputs],
            "base": self.base0.tree,
            # A review round never reuses another one's work, even on the same tree (#1240).
            **({"review_round": self.review_round} if self.review_round != 1 else {}),
        }, sort_keys=True).encode("utf-8")).hexdigest()

    def load_earlier(self) -> None:
        """Find the attempt to reuse. The latest earlier attempt with records decides:
        withdrawn, or run in another context, nothing is reused. One that stopped
        while it was still replaying (no ``resumed`` record) added nothing, so the
        attempt it replayed is looked at instead. Every record is proved again where
        it is used (:meth:`_reuse_lead`, :meth:`_restore`)."""
        from garuda.flows.delegate import progress_path, read_progress

        chosen = None
        for earlier in range(self.attempt - 1, 0, -1):
            rows = read_progress(progress_path(self.runner.dir, self.step_id, earlier))
            if rows and _round_recorded(rows) != self.review_round:
                break  # another review round's attempts: nothing reused, own total (#1240)
            self.started_earlier += _sessions_started(rows)
            if chosen is None and rows:
                start = next((row for row in rows if row.get("event") == "start"), {})
                if (start.get("context") != self.context_digest()
                        or any(row.get("event") == "withdrawn" for row in rows)):
                    chosen = (earlier, [])
                elif type(start.get("reuses")) is not int \
                        or any(row.get("event") == "resumed" for row in rows):
                    chosen = (earlier, rows)
        if chosen is not None:
            self.history = _turns(chosen[1])
            self.reuse_from = chosen[0] if self.history else None

    async def _go_live(self) -> None:
        """Before the first session of this attempt: from here on nothing recorded is
        reused, and this attempt's records are the ones a later attempt reads."""
        if self.live:
            return
        if self.reuse_from is not None:
            await self._record({"event": "resumed", "attempt": self.attempt,
                                "from": self.reuse_from, **self.reused})
        self.live = True

    @staticmethod
    def _copied(row: dict) -> dict:
        """An earlier attempt's record as this one reuses it (as a delegate step's)."""
        return {**row, "reused_from": row.get("attempt"),
                "settled_at": row.get("settled_at", row.get("at"))}

    def _reusable_lead(self, row: dict, turn: int) -> bool:
        """Whether a recorded lead decision still holds: its stored plan and summary
        match their digests and its tasks pass the checks of a live reply."""
        from garuda.config.garuda_yaml import ORCHESTRATE_MAX_PARALLEL
        from garuda.flows.delegate import validate_tasks

        try:
            if row.get("plan") is not None and not self._stored(row["plan"], "plan"):
                return False
            if row.get("decision") == "summary":
                return self._stored(row.get("summary"), "summary")
            if row.get("decision") != "tasks" or turn >= self.max_turns:
                return False
            prefix = f"r{turn}-"
            if not all(task["id"].startswith(prefix) for task in row["tasks"]):
                return False
            tasks, why = validate_tasks(
                json.dumps([{**task, "id": task["id"][len(prefix):]} for task in row["tasks"]]),
                ORCHESTRATE_MAX_PARALLEL[1], task_schema(self.agents))
            return (why is None and self.check_inputs(row["tasks"]) is None
                    and [{**task, "id": prefix + task["id"]} for task in tasks] == row["tasks"])
        except Exception:  # noqa: BLE001 - a record is data: unusable, never an error
            return False

    def _stored(self, ref, kind: str) -> bool:
        """Whether a recorded artifact is still there with its digest."""
        try:
            return ref["type"] == kind and isinstance(self._load(ref), str)
        except Exception:  # noqa: BLE001 - missing, changed or malformed: not reused
            return False

    async def _reuse_lead(self, turn: int) -> dict | None:
        """The recorded decision of lead turn ``turn``, copied into this attempt's
        records, or None: the turn runs. A turn whose round could not be combined
        runs again; after a stall (two failed rounds) the last round's tasks do, and
        the count of failed rounds starts over."""
        from garuda.flows.engine import _settled_sync

        seen = self.history.get(turn)
        if self.live or seen is None or seen["round"] == "refused" \
                or not await _settled_sync(self._reusable_lead, seen["lead"], turn):
            return None
        row = self._copied(seen["lead"])
        if seen["round"] == "stalled":
            self.history[turn] = {**seen, "tasks": {}}
            row["failed_rounds"] = 0
        await self._record(row)
        self.failed_rounds = 1 if row.get("failed_rounds") == 1 else 0
        retried = bool(row.get("retried"))
        self._count_reused("turns", 2 if retried else 1)
        sessions = [sid for sid in row.get("session_ids") or [] if isinstance(sid, str) and sid]
        member = self._member(f"lead-{turn}" + ("-retry" if retried else ""), self.lead_plan,
                              None, status="settled",
                              outputs=[ref for ref in (row.get("plan"), row.get("summary"))
                                       if ref])
        member.update(session_id=(sessions or [None])[-1], session_ids=sessions,
                      reused_from=row["reused_from"])
        return {"decision": row["decision"], "tasks": row.get("tasks"),
                "plan_ref": row.get("plan"), "summary": row.get("summary"), "turn": turn,
                "session_ids": sessions, "retried": retried, **_retry(row),
                "reused_from": row["reused_from"]}

    def _count_reused(self, what: str, sessions: int) -> None:
        self.reused[what] += 1
        self.reused["sessions"] += sessions
        self.sessions += sessions

    async def _record_lead(self, turn: int, lead: dict | None, stop) -> None:
        """A live lead turn's record: a decision before anything relies on it (a failure
        to write it stops the step), or why the turn gave none."""
        entry = {"event": "lead", "attempt": self.attempt, "turn": turn}
        if lead is None:
            await self._record_settled({**entry, "status": "failed", "reason": stop.code})
            return
        await self._record({
            **entry, "status": "settled", "decision": lead["decision"],
            **({"tasks": lead["tasks"]} if lead["decision"] == "tasks" else {}),
            "plan": lead.get("plan_ref"), "summary": lead.get("summary"),
            "session_ids": lead["session_ids"], "retried": lead["retried"], **_retry(lead),
            "failed_rounds": self.failed_rounds})

    def _keep_patch(self, turn: int, label: str, result) -> dict:
        """Store a done task's patch as ``round-<turn>/<id>.patch``: what its progress
        record says of it. Raises ``CombineRefused`` when it cannot be stored."""
        from garuda.flows import combine
        from garuda.flows.delegate_edit import _write_new

        path = self.root / f"round-{turn}" / f"{label}.patch"
        if result.paths:
            try:
                path.parent.mkdir(mode=0o700, exist_ok=True)
                _write_new(path, result.patch)
            except OSError as exc:
                raise combine.CombineRefused(combine.WORKER_UNREADABLE, "its patch could not be "
                                             f"stored ({type(exc).__name__})",
                                             task=label) from exc
        paths = list(result.paths)
        return {"file": path.relative_to(self.runner.dir).as_posix() if paths else None,
                "digest": result.patch_digest, "base_tree": result.base_tree,
                "tree": result.tree,
                "paths": paths if len(json.dumps(paths)) <= _PATHS_RECORDED else None}

    def _restore(self, row: dict, task: dict, base):
        """A recorded done task's result, proved again: its notes and patch match their
        digests, the patch gives the recorded tree and paths from this ``Base_t``, and
        the change is inside the task's ``paths``. None: the task runs again."""
        from garuda.flows import combine

        try:
            patch = row["patch"]
            if patch["base_tree"] != base.tree or not self._stored(row["notes"], "notes"):
                return None
            data = b""
            if patch["file"] is not None:
                flow = self.runner.dir.resolve()
                path = flow / patch["file"]
                if path.is_symlink() or not path.is_file() \
                        or not path.resolve().is_relative_to(flow):
                    return None
                data = path.read_bytes()
            if "sha256:" + hashlib.sha256(data).hexdigest() != patch["digest"] \
                    or not isinstance(patch["paths"], list):
                return None
            combine.verify_base(base)
            result = combine.restore_worker(base, data, tree=patch["tree"],
                                            paths=patch["paths"], task=task["id"])
            combine.check_scope(result, task["paths"], task=task["id"])
            return result
        except Exception:  # noqa: BLE001 - a record is data: unusable, never an error
            return None

    async def _reuse_tasks(self, turn: int, lead: dict, base) -> dict[str, dict]:
        """The recorded rows of round ``turn``'s finished tasks, copied into this
        attempt's records: every failed task (the lead is told again) and every done one
        that :meth:`_restore` proves. A task a usage limit stopped is not finished."""
        from garuda.flows.delegate import task_digest
        from garuda.flows.engine import _settled_sync

        out: dict[str, dict] = {}
        if self.live or lead.get("reused_from") is None:
            return out
        recorded = self.history[turn]["tasks"]
        for task in lead["tasks"]:
            row, result = recorded.get(task["id"]), None
            if row is None or row.get("digest") != task_digest(task) \
                    or row.get("status") not in ("done", "failed"):
                continue
            if row["status"] == "done":
                result = await _settled_sync(self._restore, row, task, base)
                if result is None:
                    continue
            row = self._copied(row)
            if row["status"] == "failed" and row.get("notes") is not None \
                    and not await _settled_sync(self._stored, row["notes"], "notes"):
                row["notes"] = None  # a failed task's notes only inform the lead
            await self._record(row)
            self._count_reused("tasks", 1)
            plan = self.plans[self.agents[task["agent"]]["role"]]
            member = self._member(task["id"], plan, None, status=row["status"],
                                  reason=row.get("reason"), agent=task["agent"],
                                  outputs=[row["notes"]] if row.get("notes") else [])
            member.update(session_id=row.get("session_id"), reused_from=row["reused_from"])
            out[task["id"]] = {
                **row, "task": task["task"], "result": result,
                "notes": row.get("notes"),
                "changed": list(result.paths[:_LISTED]) if result is not None else []}
        return out

    async def _run_recorded(self, turn: int, task: dict, base, *, wait, slots) -> dict:
        """:meth:`run_task`, its row recorded as soon as it settles (a sibling's usage
        limit or an interruption then leaves it for the resume)."""
        from garuda.flows.delegate import task_digest

        row = await self.run_task(turn, task, base, wait=wait, slots=slots)
        await self._record({
            "event": "task", "attempt": self.attempt, "digest": task_digest(task),
            **{key: value for key, value in row.items() if key not in ("task", "result", "cause")}})
        return row

    # -- copies ------------------------------------------------------------------------

    def capture_base0(self):
        from garuda.flows import combine
        from garuda.flows.delegate_edit import _remove

        # No intent yet: whatever an interrupted start of this attempt number left is unused.
        if self.root.exists():
            _remove(self.root)
        (self.runner.dir / "orchestrate").mkdir(mode=0o700, exist_ok=True)
        self.root.mkdir(mode=0o700)
        (self.root / "bases").mkdir(mode=0o700)
        base = combine.capture_base(self.runner.workspace, self.root / "bases" / "0")
        self.tracked_caches = native.tracked_caches(self.runner.workspace)
        return base

    def _copy(self, label: str, base) -> Path:
        """A new detached repository of ``base`` for one session (or the integration
        copy), recorded in the progress file before it exists: its ``work`` path."""
        from garuda.flows import combine

        self.copies_root.mkdir(mode=0o700, exist_ok=True)
        holder = self.copies_root / secrets.token_hex(16)
        self.record({"event": "copy", "attempt": self.attempt, "label": label,
                     "dir": holder.name})
        holder.mkdir(mode=0o700)
        self.copies[label] = holder
        return combine.worker_repository(base, holder / "work")

    def _drop(self, label: str) -> None:
        from garuda.flows.delegate_edit import _remove

        holder = self.copies.pop(label, None)
        if holder is not None:
            native.drop_python_cache(holder / "work")
            _remove(holder)

    def _capture_integration(self, turn: int):
        """``Base_t``: the integration copy as it is now, in its own base repository."""
        from garuda.flows import combine

        return combine.capture_base(self.integration, self.root / "bases" / str(turn))

    def _recorded_copies(self) -> list[Path]:
        from garuda.flows.delegate import read_progress

        return [self.copies_root / row["dir"] for row in read_progress(self.progress)
                if row.get("event") == "copy" and row.get("attempt") == self.attempt
                and isinstance(row.get("dir"), str) and _COPY_NAME.fullmatch(row["dir"])]

    def cleanup(self) -> None:
        """Every copy (sessions' and the integration copy) and every base repository go;
        the rounds' patches stay. Never raises."""
        from garuda.flows.delegate_edit import _remove

        try:
            try:
                recorded = self._recorded_copies()
            except Exception:  # noqa: BLE001 - the in-memory list still goes
                recorded = []
            for holder in set(self.copies.values()) | set(recorded):
                native.drop_python_cache(holder / "work")
                _remove(holder)
            self.copies.clear()
            _remove(self.root / "bases")
            for folder in (self.copies_root, self.root, self.root.parent):
                try:
                    folder.rmdir()  # only when empty: another attempt's copy or patches stay
                except OSError:
                    pass
        except Exception:  # noqa: BLE001 - cleanup never unsettles the step
            pass

    # -- sessions ----------------------------------------------------------------------

    def capacity_wait(self):
        from garuda.flows.delegate import CAPACITY_WAIT_SEC, _CapacityWait

        budget = CAPACITY_WAIT_SEC
        if self.limits is not None and self.limits.deadline_sec:
            budget = min(budget, self.limits.deadline_sec)
        return _CapacityWait(budget)

    def limits_of(self, plan):
        """The limits a session of ``plan`` gets: the step's, always with a deadline on
        the native loop."""
        return native.limits(self.limits) if native.is_native(plan) else self.limits

    async def _launch(self, launch, *, wait, slots=None):
        """The launcher's result; a launch refused for harness capacity gives its slot
        back and tries again while ``wait`` lasts (as a delegate step's sessions do)."""
        from garuda.flows import delegate
        from garuda.flows.engine import StepCleanupUnproved, StepResult
        from garuda.runtime.capacity import CapacityUnavailable
        from garuda.runtime.roles import RoleRefused
        from garuda.workspace.confined_acp import ConfinementRefused

        def started():
            if native.is_native(launch.role_plan):
                return native.start(self._call, launch)
            return self._call(launch)

        while True:
            try:
                if slots is None:
                    return await started()
                async with slots:
                    return await started()
            except CapacityUnavailable:
                left = wait.left()
                if left <= 0:
                    return StepResult("", False, "", error=(
                        f"no {launch.role_plan.runtime_id} capacity became free before the "
                        "wait for capacity ended"), error_code=delegate.CAPACITY_CODE)
            except delegate._LaunchError:
                raise
            except ConfinementRefused as exc:  # before its harness starts (#1239): settled
                if launch.require_owned:
                    # An owned session's refusal arrives as a RoleRefused once nothing of it
                    # is left (#1253); this one proves nothing, so it stays unproved.
                    raise delegate._LaunchError(exc) from exc
                return StepResult("", False, "", error=str(exc),
                                  refusal={"code": exc.code, "message": exc.message})
            except (RoleRefused, StepCleanupUnproved) as exc:
                raise delegate._Quarantine(exc, launch.role_plan.role) from exc
            except Exception as exc:
                raise delegate._LaunchError(exc) from exc
            await delegate._sleep(min(delegate.CAPACITY_POLL_SEC, max(left, 0.0)))

    async def session(self, label: str, plan, prompt: str, workspace: Path, *,
                      approve: tuple = (), turns=None, wait=None, slots=None, reply=None):
        """One session in ``workspace`` (its own copy) with its role's own plan,
        permissions and harness mode; no lease capability (it takes its own lease on
        its copy; an owned one borrows the flow's, #1242) and no approval handler (an
        ask nothing approves is denied). A native session also gets the workspace its
        copy is of and, for a lead, ``reply``'s tools
        (:class:`~garuda.flows.orchestrate_native.LeadReply`)."""
        from garuda.flows.engine import StepLaunch

        self.sessions += 1
        self.started += 1
        extra: dict[str, Any] = {}
        if native.is_native(plan):
            extra["copy_of"] = str(self.runner.workspace)
            if reply is not None:
                # An owned worker gets the tools' values and rebuilds them (#1247).
                extra.update({"lead_reply": reply.record()} if self.owned
                             else {"extra_tools": reply.tools}, reply_ends_turn=reply.forced)
        if self.separated(plan):
            extra["separated"] = True
        launch = StepLaunch(
            flow_session=self.runner.flow_session, step_id=f"{self.step_id}:{label}",
            role=plan.role, role_plan=plan, prompt=prompt, workspace=str(workspace),
            capability=None, attempt=self.attempt, store=self.runner.store,
            # On the native loop this is the readonly ceiling, for either spelling of a
            # read-only role (#1239); a harness role's own plan already carries it.
            no_edits=native.is_native(plan) and read_only(plan),
            limits=self.limits_of(plan), turns=turns, approve_kinds=tuple(approve), **extra)
        outcome = await self._owned_launch(launch, wait=wait, slots=slots)
        self.outcomes.append(outcome)
        return outcome

    def separated(self, plan) -> bool:
        """Whether ``plan``'s sessions run in the opt-in read-only tier without Docker
        (#1137): on the host in their throwaway copy, never called confined."""
        return self.runner._separated(plan, no_edits=False)

    async def _cause(self, outcome):
        from garuda.flows.engine import _settled_sync

        return await _settled_sync(self.runner._step_cause, outcome)

    def _member(self, label: str, plan, outcome, *, status: str, reason: str | None = None,
                outputs=(), agent: str | None = None) -> dict:
        member = {"role": label, "role_name": plan.role,
                  "session_id": (outcome.session_id or None) if outcome is not None else None,
                  "success": status in ("done", "settled"), "status": status,
                  "outputs": list(outputs), "role_plan": plan.record()}
        if agent is not None:
            member["agent"] = agent
        if self.separated(plan):
            member["readonly_tier"] = "separated"
        if reason:
            member["reason"] = reason
        self.members.append(member)
        return member

    def _cap_stop(self, what: str, need: int = 1):
        total = ATTEMPTS_FACTOR * self.cap
        if self.started_earlier + self.started + need > total:
            return _stopped(SESSIONS_STOP, f"every attempt of step {self.step_id} together "
                            + (f"in review round {self.review_round} "
                               if self.review_round != 1 else "") + "may "
                            f"start {total} sessions, and {self.started_earlier + self.started} "
                            f"were started before {what}; nothing was applied, and a resume "
                            "stops here again: start a new flow", self.step_id)
        if self.sessions + need <= self.cap:
            return None
        return _stopped("flow.step_failed", f"step {self.step_id} reached its cap of {self.cap} "
                        f"sessions before {what}; nothing was applied", self.step_id)

    def task_room(self, turn: int) -> int:
        """How many tasks round ``turn`` may run: ``max_parallel``, less when the session
        cap must keep two sessions for each lead turn still to come."""
        if turn >= self.max_turns:
            return 0
        return max(0, min(self.max_parallel,
                          self.cap - self.sessions - 2 * (self.max_turns - turn)))

    # -- the lead ----------------------------------------------------------------------

    def _agent_rows(self) -> list[dict]:
        rows = []
        for name, agent in self.agents.items():
            plan = self.plans[agent["role"]]
            rows.append({"name": name, "role": agent["role"], "runtime": plan.runtime_id,
                         "model": plan.model_id, "web": agent["web"], "prompt": agent["prompt"],
                         "read_only": read_only(plan)})
        return rows

    def _ledger_view(self) -> list[dict]:
        from garuda.flows import prompting

        out = []
        for row in self.ledger:
            text = row["task"]
            if len(text) > prompting.ORCHESTRATOR_LEDGER_TASK:
                text = text[:prompting.ORCHESTRATOR_LEDGER_TASK] + " [cut]"
            changed = row.get("changed") or []
            view = {"id": row["id"], "round": row["round"], "agent": row["agent"],
                    "status": row["status"], "task": text, "paths": row["paths"],
                    "inputs": row["inputs"], "changed": changed[:20]}
            if len(changed) > 20:
                view["changed_more"] = len(changed) - 20
            if row.get("reason"):
                view["reason"] = row["reason"]
            out.append(view)
        return out

    def _notes_of(self, rows) -> list[tuple[str, str, str]]:
        return [(row["id"], row["status"], self._load(row["notes"])) for row in rows
                if row.get("notes")]

    def lead_prompt(self, turn: int, note: str | None, sizes: list) -> str:
        from garuda.flows import orchestrate_review, prompting

        last = max((row["round"] for row in self.ledger), default=None)
        latest = [row for row in self.ledger if row["round"] == last]
        older = [row for row in self.ledger if row["round"] != last]
        return prompting.assemble_orchestrator(
            task=self.runner.task, flow=self.runner.name, step=self.step,
            role=self.lead_plan.role, inputs=self.inputs, turn=turn, max_turns=self.max_turns,
            agents=self._agent_rows(), ledger=self._ledger_view(),
            latest=self._notes_of(latest), older=self._notes_of(older),
            plan=self._load(self.plan_ref) if self.plan_ref else None, diff=self.round_diff,
            rounds_left=self.max_turns - turn, max_tasks=self.task_room(turn),
            max_inputs=MAX_INPUTS, note=note, attached=self.attached, sizes=sizes,
            native=native.is_native(self.lead_plan), read_only=read_only(self.lead_plan),
            allow=_approved_commands(self.lead_plan)) \
            + orchestrate_review.findings_block(self.findings, sizes)

    def reply_rules(self, turn: int) -> "ReplyRules":
        """What lead turn ``turn`` may reply now."""
        return ReplyRules(
            turn=turn, last=turn >= self.max_turns, room=self.task_room(turn),
            agents=tuple(self.agents),
            read_only=tuple(name for name, agent in self.agents.items()
                            if read_only(self.plans[agent["role"]])),
            earlier={row["id"]: row["status"] for row in self.ledger})

    def check_inputs(self, tasks: list[dict]) -> str | None:
        """Every task's ``inputs`` name tasks of earlier rounds that finished (``done``)."""
        return ReplyRules.check_inputs(tasks, {row["id"]: row["status"] for row in self.ledger})

    def lead_reply(self, turn: int):
        """A native lead session's reply tools for ``turn``; None for an ACP lead."""
        if not native.is_native(self.lead_plan):
            return None

        def check(reply: str) -> str | None:
            problem = self.parse_lead(reply, turn)[1]
            return problem[1] if problem is not None else None

        room = self.task_room(turn)
        return native.LeadReply(check, agents=self.agents, max_tasks=room,
                                max_inputs=MAX_INPUTS, forced=room < 1,
                                rules=lambda: self.reply_rules(turn))

    def parse_lead(self, reply: str, turn: int, *, plain: bool = False,
                   ) -> tuple[dict | None, tuple[str, str] | None]:
        """The lead's decision, or ``(code, problem)`` in Garuda's words. ``plain``: a
        reply without any block is the summary (a native lead's last turn)."""
        return self.reply_rules(turn).parse(reply, plain=plain)

    async def lead_turn(self, turn: int, base):
        """Run lead turn ``turn`` in throwaway copies of ``base``: its record, or a stop."""
        from garuda.flows import artifacts as art
        from garuda.flows.delegate import _reraise_cancellation
        from garuda.flows.engine import _settled_sync

        note, sessions, why = None, [], None
        for tries in (0, 1):
            label = f"lead-{turn}" + ("-retry" if tries else "")
            stop = self._cap_stop(f"lead turn {turn}")
            if stop is not None:
                return None, stop
            sizes: list[dict] = []
            try:
                prompt = self.lead_prompt(turn, note, sizes)
            except art.ArtifactError as exc:
                return None, _stopped(exc.code, str(exc), self.step_id)
            except Exception as exc:  # noqa: BLE001 - recorded text never unsettles the step
                _reraise_cancellation()
                return None, _stopped("flow.step_failed", f"the prompt for lead turn {turn} "
                                      f"could not be built ({type(exc).__name__})", self.step_id)
            if self.first_prompt is None:
                self.first_prompt = (prompt, sizes)
            try:
                work = await _settled_sync(self._copy, label, base)
            except Exception as exc:  # noqa: BLE001 - no copy: a settled stop
                _reraise_cancellation()
                await _settled_sync(self._drop, label)
                return None, _stopped("flow.step_failed", f"the copy for lead turn {turn} could "
                                      f"not be made ({_why(exc)}); nothing was applied",
                                      self.step_id)
            submitted, plain = self.lead_reply(turn), False
            try:
                outcome = await self.session(label, self.lead_plan, prompt, work,
                                             reply=submitted)
            finally:
                await _settled_sync(self._drop, label)  # nothing the lead changed is kept
            if submitted is not None:
                outcome, plain = submitted.settle(outcome)
            sessions.append(outcome.session_id)
            try:
                handled = await self._lead_reply(turn, tries, label, outcome, sessions,
                                                 plain=plain)
            except Exception as exc:  # noqa: BLE001 - a lead's reply never unsettles the step
                _reraise_cancellation()
                return None, _stopped("flow.step_failed", f"Garuda could not handle the reply "
                                      f"of lead turn {turn} ({type(exc).__name__})", self.step_id)
            if handled[0] == "done":
                if handled[1] is not None and why:
                    handled[1]["retry_reason"] = why
                return handled[1], handled[2]
            note, why = handled[1], _why_retried(handled[2])
        raise AssertionError("the retry session always settles the turn")

    async def _lead_reply(self, turn: int, tries: int, label: str, outcome, sessions: list,
                          *, plain: bool = False):
        """One lead session's reply: ``("done", decision, stop)`` or
        ``("retry", note, why)``."""
        from garuda.flows.engine import _failed, _liveness_stop, _settled_sync

        what = f"lead turn {turn} of step {self.step_id}"
        stop = None
        if not outcome.success:
            cause = await self._cause(outcome)
            if outcome.refusal is not None:
                stop = _stopped(outcome.refusal["code"], outcome.refusal["message"], self.step_id)
                stop.settled_refusal = True
            elif outcome.quota_wait or self.runner._limit_pause(self.lead_plan, cause):
                stop = _stopped("flow.quota_wait", _failed(what, outcome, cause), self.step_id,
                                cause)
            else:
                stop = _liveness_stop(what, outcome, self.limits_of(self.lead_plan),
                                      self.step_id, cause, self.runner._resume_hint()) \
                    or await _settled_sync(self.runner._infra_stop, self.step_id,
                                           _failed(what, outcome, cause), cause) \
                    or _stopped("flow.step_failed", _failed(what, outcome, cause), self.step_id,
                                cause)
            self._member(label, self.lead_plan, outcome, status="failed", reason=stop.code)
            return "done", None, stop
        try:
            decision, problem = self.parse_lead(outcome.output, turn, plain=plain)
        except Exception:  # noqa: BLE001 - the lead's reply never escapes the step
            from garuda.flows.delegate import OUTPUT_STOP, _reraise_cancellation

            _reraise_cancellation()
            decision, problem = None, (OUTPUT_STOP, "it could not be read")
        if problem is not None:
            self._member(label, self.lead_plan, outcome, status="invalid", reason=problem[0])
            if tries:
                stop = _stopped(
                    problem[0], f"the lead's reply on turn {turn} of step {self.step_id} could "
                    f"not be used after one retry: {problem[1]}; nothing was applied",
                    self.step_id)
                # Read by run(): the last turn's unusable reply keeps the accepted work.
                stop.unusable_reply = (problem[1], list(sessions))
                return "done", None, stop
            return "retry", (f"[garuda] Your last reply could not be used: {problem[1]}. Reply "
                             "again in full, ending with the blocks described above."
                             if not native.is_native(self.lead_plan) else
                             f"[garuda] Your last reply could not be used: {problem[1]}. Reply "
                             "again in full, as described above."), problem[1]
        member = self._member(label, self.lead_plan, outcome, status="settled")
        stored = await self._store_lead(decision, turn, outcome.session_id)
        if not isinstance(stored, dict):
            return "done", None, stored
        member["outputs"] = [ref for ref in (stored.get("plan"), stored.get("summary")) if ref]
        decision.update(stored, turn=turn, session_ids=list(sessions), retried=bool(tries))
        return "done", decision, None

    async def _store_lead(self, decision: dict, turn: int, session_id: str):
        from garuda.flows import artifacts as art
        from garuda.flows.delegate import _reraise_cancellation
        from garuda.flows.engine import _settled_sync

        out: dict[str, Any] = {}
        try:
            if decision.get("plan"):
                out["plan_ref"] = out["plan"] = (await _settled_sync(
                    art.store, self.runner.dir, type="plan", content=decision["plan"],
                    step=f"{self.step_id}-lead-{turn}", session_id=session_id,
                    attempt=self.attempt, workspace_version=self.version)).to_dict()
            if decision["decision"] == "summary":
                out["summary"] = (await _settled_sync(
                    art.store, self.runner.dir, type="summary", content=decision["summary"],
                    step=self.step_id, session_id=session_id, attempt=self.attempt,
                    workspace_version=self.version)).to_dict()
        except art.ArtifactError as exc:
            return _stopped(exc.code, str(exc), self.step_id)
        except Exception as exc:  # noqa: BLE001 - settled as a failed step, never unsettled
            _reraise_cancellation()
            return _stopped("flow.step_failed", f"the lead's output could not be stored "
                            f"({type(exc).__name__})", self.step_id)
        return out

    # -- the agents --------------------------------------------------------------------

    def agent_prompt(self, task: dict) -> str:
        from garuda.flows import prompting

        agent = self.agents[task["agent"]]
        known = {row["id"]: row for row in self.ledger}
        inputs = [(ref, self._load(known[ref]["notes"])) for ref in task["inputs"]]
        return prompting.assemble_agent(
            task=self.runner.task, flow=self.runner.name, step=self.step, name=task["agent"],
            role=agent["role"], prompt=agent["prompt"], label=task["id"], brief=task,
            inputs=inputs, web=agent["web"],
            native=native.is_native(self.plans[agent["role"]]),
            allow=_approved_commands(self.plans[agent["role"]]))

    def _needs_built_notes(self, plan, outcome) -> bool:
        """Whether a native agent finished with a summary and no ``notes`` block."""
        from garuda.flows import artifacts as art

        if not native.is_native(plan) or not outcome.output.strip():
            return False
        try:
            return "notes" not in art.extract(outcome.output)
        except art.ArtifactError:
            return False  # malformed: _notes refuses it

    async def _notes(self, outcome, label: str, built: str | None = None,
                     ) -> tuple[dict | None, str | None]:
        """The stored notes ref of an agent's reply (or of the notes Garuda ``built``), or
        why there is none (as a delegate worker's notes)."""
        from garuda.context.redact import redact_text
        from garuda.flows import artifacts as art
        from garuda.flows import prompting
        from garuda.flows.delegate import _encodable
        from garuda.flows.engine import _settled_sync

        try:
            notes = built if built is not None else art.extract(outcome.output).get("notes")
        except art.ArtifactError:
            return None, "its notes block was malformed"
        if notes is None:
            return None, "it gave no notes block"
        if not _encodable(notes):
            return None, "its notes have text that is not valid Unicode (a lone surrogate)"
        size = len(notes) if len(notes) > art.MAX_ARTIFACT_CHARS else len(redact_text(notes)[0])
        if size > prompting.DELEGATE_NOTES_MAX:
            return None, (f"its notes were {size} characters (at most "
                          f"{prompting.DELEGATE_NOTES_MAX})")
        try:
            ref = await _settled_sync(
                art.store, self.runner.dir, type="notes", content=notes,
                step=f"{self.step_id}-{label}", session_id=outcome.session_id,
                attempt=self.attempt, workspace_version=self.version)
        except art.ArtifactError as exc:
            return None, f"its notes could not be stored ({exc.code})"
        return ref.to_dict(), None

    def _capture(self, label: str, base, task: dict):
        """Check the base, capture and scope-check a task's copy, without the untracked
        caches running code left (#1250). Raises ``CombineRefused`` only."""
        from garuda.flows import combine

        holder = self.copies.get(label)
        if holder is None:
            raise combine.CombineRefused(combine.WORKER_UNREADABLE, "the task has no copy",
                                         task=task["id"])
        combine.verify_base(base)
        native.drop_caches(holder / "work", base, self.tracked_caches)
        result = combine.capture_worker(holder / "work", base, task=task["id"])
        combine.check_scope(result, task["paths"], task=task["id"])
        return result

    async def run_task(self, turn: int, task: dict, base, *, wait, slots) -> dict:
        """One task: its row whatever its agent did (only a launcher failure, a
        quarantine or a cancellation leaves without one). Its copy always goes."""
        from garuda.flows import combine, delegate, long_step, prompting
        from garuda.flows.engine import LIMIT_CAUSE_CODES, _settled_sync

        label = task["id"]
        agent = self.agents[task["agent"]]
        plan = self.plans[agent["role"]]
        row = {"id": label, "round": turn, "agent": task["agent"], "role": agent["role"],
               "runtime": plan.runtime_id, "model": plan.model_id, "web": agent["web"],
               "task": task["task"], "paths": list(task["paths"]),
               "inputs": list(task["inputs"]), "status": "failed", "reason": None,
               "notes": None, "changed": [], "session_id": None, "result": None}
        outcome = None
        try:
            try:
                prompt = self.agent_prompt(task)
                spec = None if native.is_native(plan) else long_step.turn_spec(
                    step=label, attempt=self.attempt, outputs=["notes"], run=None,
                    progress_path=None, baseline_session=None)
            except Exception:  # noqa: BLE001 - the lead's task text never unsettles the step
                delegate._reraise_cancellation()
                row["reason"] = "its assignment could not be prepared"
                return row
            try:
                work = await _settled_sync(self._copy, label, base)
            except Exception as exc:  # noqa: BLE001 - no copy: a failed task
                delegate._reraise_cancellation()
                row["reason"] = f"its copy could not be made ({_why(exc)})"
                return row
            outcome = await self.session(label, plan, prompt, work,
                                         approve=delegate.WORKER_KINDS if agent["web"] else (),
                                         turns=spec, wait=wait, slots=slots)
            row["session_id"] = outcome.session_id or None
            if not outcome.success:
                cause = await self._cause(outcome)
                if outcome.quota_wait or (cause or {}).get("code") in LIMIT_CAUSE_CODES:
                    if outcome.quota_wait or self.runner._limit_pause(plan, cause):
                        row.update(status="quota", reason="stopped by a usage limit",
                                   cause=cause)
                    else:
                        row["reason"] = (f"stopped by a {plan.runtime_id} usage limit (only a "
                                         "Claude limit pauses the flow)")
                elif outcome.liveness in ("deadline", "silence"):
                    row["reason"] = ("ran past its deadline" if outcome.liveness == "deadline"
                                     else "was silent past its silence limit")
                elif outcome.refusal is not None and (native.is_native(plan) or read_only(plan)):
                    row["reason"] = str(outcome.refusal["message"])[:600]
                elif outcome.refusal is not None:
                    row["reason"] = f"its harness refused to start ({outcome.refusal['code']})"
                elif outcome.error_code == delegate.CAPACITY_CODE:
                    row["reason"] = "no harness capacity became free"
                elif outcome.native_end:
                    row["reason"] = ("its session ended without an accepted task_complete "
                                     f"({outcome.native_end})")
                else:
                    row["reason"] = "its session failed"
                    # For the user's table only (redacted, bounded): the lead's prompt
                    # carries Garuda's own reason, never a harness's words.
                    row["error"] = (cause or {}).get("detail") or (cause or {}).get("code")
                return row
            build = self._needs_built_notes(plan, outcome)
            if not build:
                ref, why = await self._notes(outcome, label)
                if ref is None:
                    row["reason"] = why
                    return row
                row["notes"] = ref
            try:
                result = await _settled_sync(self._capture, label, base, task)
                row["patch"] = await _settled_sync(self._keep_patch, turn, label, result)
            except combine.CombineRefused as exc:
                row.update(reason=f"{exc.code}: {exc.message}",
                           refusal={"code": exc.code, "message": exc.message})
                return row
            except Exception as exc:  # noqa: BLE001 - a task's copy never unsettles the step
                delegate._reraise_cancellation()
                row.update(reason=f"{combine.WORKER_UNREADABLE}: its work could not be captured",
                           refusal={"code": combine.WORKER_UNREADABLE,
                                    "message": f"its work could not be captured "
                                               f"({type(exc).__name__})"})
                return row
            if build:  # after the capture: they name the files Garuda measured
                ref, why = await self._notes(outcome, label, native.built_notes(
                    outcome.output, result.paths, prompting.DELEGATE_NOTES_MAX))
                if ref is None:
                    row["reason"] = why
                    return row
                row["notes"] = ref
            row.update(status="done", result=result, changed=list(result.paths[:_LISTED]),
                       changed_total=len(result.paths))
            return row
        finally:
            await _settled_sync(self._drop, label)
            if outcome is not None or row["reason"] is not None:
                self._member(label, plan, outcome, status=row["status"], reason=row["reason"],
                             outputs=[row["notes"]] if row["notes"] else [],
                             agent=task["agent"])

    async def run_round(self, turn: int, lead: dict, base) -> Any:
        """Round ``turn``: its tasks in their own copies of ``base`` (``Base_t``), then the
        accepted ones into the integration copy. A stop or None."""
        from garuda.flows import combine

        tasks = lead["tasks"]
        before = len(self.members)
        reused = await self._reuse_tasks(turn, lead, base)
        live = [task for task in tasks if task["id"] not in reused]
        if live:
            stop = self._cap_stop(f"round {turn}", len(live))
            if stop is not None:
                return stop
            await self._go_live()
        ceilings: dict[str, asyncio.Semaphore] = {}
        for task in tasks:
            plan = self.plans[self.agents[task["agent"]]["role"]]
            if plan.runtime_id not in ceilings:
                ceiling = (plan.harness or {}).get("max_parallel")
                ceilings[plan.runtime_id] = asyncio.Semaphore(
                    min(self.max_parallel, ceiling) if isinstance(ceiling, int) and ceiling > 0
                    else self.max_parallel)
        wait = self.capacity_wait()  # one budget for the round, from its first refusal
        results = await asyncio.gather(*(self._run_recorded(
            turn, task, base, wait=wait,
            slots=ceilings[self.plans[self.agents[task["agent"]]["role"]].runtime_id])
            for task in live), return_exceptions=True)
        order = {task["id"]: position for position, task in enumerate(tasks)}
        self.members[before:] = sorted(self.members[before:],
                                       key=lambda member: order.get(member["role"], len(order)))
        for item in results:
            if isinstance(item, asyncio.CancelledError):
                raise item
        for item in results:
            if isinstance(item, BaseException):
                raise item
        ran = {row["id"]: row for row in results}
        results = [reused.get(task["id"]) or ran[task["id"]] for task in tasks]
        self.ledger += results
        record = {"round": turn,
                  "lead": {"turn": turn, "session_ids": lead.get("session_ids") or [],
                           "decision": "tasks", "retried": bool(lead.get("retried")),
                           **_retry(lead),
                           **({"reused_from": lead["reused_from"]}
                              if lead.get("reused_from") is not None else {})},
                  "tasks": [_task_record(row) for row in results], "combined": None}
        self.rounds.append(record)
        limited = [row for row in results if row["status"] == "quota"]
        if limited:
            cause = next((row.get("cause") for row in limited if row.get("cause")), None)
            labels = ", ".join(row["id"] for row in limited)
            return _stopped("flow.quota_wait", f"round {turn} of step {self.step_id}: {labels} "
                            "stopped on a usage limit; nothing was applied, and "
                            f"{self.runner._resume_hint()} keeps the finished rounds and tasks "
                            "and runs only the unfinished tasks again", self.step_id, cause)
        accepted = [row for row in results if row["status"] == "done" and row["result"].paths]
        self.round_diff = None
        if accepted:
            try:
                combination = await self._integrate(turn, base, accepted)
            except combine.CombineRefused as exc:
                record["combined"] = {"status": "refused", "code": exc.code,
                                      "message": exc.message}
                await self._record_round(turn, "refused")
                return _stopped("flow.step_failed", f"Garuda could not combine round {turn} of "
                                f"step {self.step_id}: {exc.message}; nothing was applied",
                                self.step_id, {"code": exc.code, "detail": exc.message[:500]})
            record["combined"] = {"status": "applied", "paths": len(combination.paths)}
        if all(row["status"] == "failed" for row in results):
            self.failed_rounds += 1
        else:
            self.failed_rounds = 0
        await self._record_round(turn, "stalled" if self.failed_rounds >= 2 else "settled")
        if self.failed_rounds >= 2:
            detail = "; ".join(f"{row['id']}: {row['reason']}" for row in results)
            return _stopped(STALLED_STOP, f"every task of rounds {turn - 1} and {turn} of step "
                            f"{self.step_id} failed, so nothing changed for two rounds; the "
                            f"step stopped and nothing was applied ({detail[:400]}); "
                            f"{self.runner._resume_hint()} keeps the earlier rounds and runs "
                            f"round {turn}'s tasks again",
                            self.step_id, {"code": STALLED_STOP, "detail": detail[:500]})
        return None

    async def _record_round(self, turn: int, status: str) -> None:
        await self._record({"event": "round", "attempt": self.attempt, "round": turn,
                            "status": status})

    async def _integrate(self, turn: int, base, accepted: list[dict]):
        """Prove the round's accepted results together against ``base`` and apply them to
        the integration copy only. Raises ``CombineRefused``."""
        from garuda.context.redact import redact_text
        from garuda.flows import combine
        from garuda.flows.engine import _settled_sync

        def integrate():
            combine.verify_base(base, objects=True)
            combination = combine.prove_combination(
                base, [combine.DoneWorker(row["id"], row["paths"], row["result"])
                       for row in accepted])
            combine.apply_combination(self.integration, base, combination)
            return combination

        try:
            combination = await _settled_sync(integrate)
        except combine.CombineRefused:
            raise
        except Exception as exc:  # noqa: BLE001 - only the integration copy was touched
            from garuda.flows.delegate import _reraise_cancellation

            _reraise_cancellation()
            raise combine.CombineRefused(combine.CONFLICT, "the round's work could not be "
                                         f"combined ({type(exc).__name__})") from exc
        self.accepted_paths += [path for row in accepted for path in row["paths"]]
        text = combination.patch[:_DIFF_KEEP].decode("utf-8", errors="replace")
        self.round_diff = redact_text(text)[0]
        return combination

    # -- the attempt -------------------------------------------------------------------

    async def run(self):
        """Lead turns and rounds until a summary or a stop; the stop or None."""
        from garuda.flows.engine import _settled_sync

        self.integration = await _settled_sync(self._copy, "integration", self.base0)
        for turn in range(1, self.max_turns + 1):
            base = await _settled_sync(self._capture_integration, turn)
            lead, stop = await self._reuse_lead(turn), None
            if lead is None:
                await self._go_live()
                lead, stop = await self.lead_turn(turn, base)
                await self._record_lead(turn, lead, stop)
            if stop is not None and turn == self.max_turns and self.accepted_paths \
                    and getattr(stop, "unusable_reply", None):
                # The last, summary-only turn gave no usable summary after its retry: keep
                # the accepted work under a summary Garuda writes (#1236).
                return await self._garuda_summary(turn, *stop.unusable_reply) or None
            if stop is not None:
                return stop
            if lead.get("plan_ref"):
                self.plan_ref = lead["plan_ref"]
            if lead["decision"] == "summary":
                self.summary_ref = lead["summary"]
                self.final = {"turn": turn, "decision": "summary",
                              "session_ids": lead["session_ids"], "retried": lead["retried"],
                              **_retry(lead),
                              **({"reused_from": lead["reused_from"]}
                                 if lead.get("reused_from") is not None else {})}
                return None
            stop = await self.run_round(turn, lead, base)
            await _settled_sync(_remove_base, self.root / "bases" / str(turn))
            if stop is not None:
                return stop
        raise AssertionError("the last lead turn always summarizes or stops")

    def garuda_summary_text(self, problem: str) -> str:
        """The summary Garuda writes when the lead's last turn gave none: why, and the task
        table (id, agent, status, files changed), in Garuda's words and recorded facts."""
        lines = [f"[garuda] The lead did not write a summary: its last reply could not be "
                 f"used after one retry ({str(problem)[:300]}). Garuda applied the accepted "
                 "work of the tasks marked done below; this summary is Garuda's, not the "
                 "lead's.", "", "| id | agent | status | files changed |", "|---|---|---|---|"]
        for row in self.ledger:
            status = row["status"] if row["status"] == "done" else \
                f"{row['status']}: {str(row.get('reason') or '')[:200]}"
            changed = ", ".join(row.get("changed") or []) or "none"
            if (row.get("changed_total") or 0) > len(row.get("changed") or []):
                changed += f" (and {row['changed_total'] - len(row['changed'])} more)"
            cells = [str(cell).replace("|", "\\|").replace("\n", " ")
                     for cell in (row["id"], row["agent"], status, changed)]
            lines.append("| " + " | ".join(cells) + " |")
        return "\n".join(lines)

    async def _garuda_summary(self, turn: int, problem: str, sessions: list):
        """Store :meth:`garuda_summary_text` as the step's summary and set the warning:
        None, or a stop when it cannot be stored."""
        from garuda.flows import artifacts as art
        from garuda.flows.delegate import _reraise_cancellation
        from garuda.flows.engine import _settled_sync

        try:
            self.summary_ref = (await _settled_sync(
                art.store, self.runner.dir, type="summary",
                content=self.garuda_summary_text(problem), step=self.step_id,
                session_id=(sessions or [None])[-1], attempt=self.attempt,
                workspace_version=self.version)).to_dict()
        except Exception as exc:  # noqa: BLE001 - settled as a failed step, never unsettled
            _reraise_cancellation()
            return _stopped("flow.step_failed", f"the lead gave no usable summary and Garuda's "
                            f"could not be stored ({type(exc).__name__}); nothing was applied",
                            self.step_id)
        self.warning = {"code": SUMMARY_WARNING, "message": (
            f"the lead gave no usable summary on its last turn (turn {turn}) after one retry: "
            f"{str(problem)[:300]}; Garuda applied the accepted work and wrote the summary "
            "(the task table)")}
        self.final = {"turn": turn, "decision": "garuda_summary", "session_ids": list(sessions),
                      "retried": True}
        return None

    def _final_combination(self):
        """The integration copy's whole work against ``Base_0``: captured, checked against
        the union of the accepted paths, proved. Raises ``CombineRefused``."""
        from garuda.flows import combine

        combine.verify_base(self.base0, objects=True)
        result = combine.capture_worker(self.integration, self.base0, task=FINAL_TASK)
        _check_union(result, self.accepted_paths)
        cover = _cover(self.accepted_paths)
        if len(cover) <= combine.MAX_TASK_PATHS:
            return combine.prove_combination(self.base0,
                                             [combine.DoneWorker(FINAL_TASK, cover, result)])
        # More path prefixes than one task may name: the result was proved against its tree
        # when captured and was checked above, and the apply proves the patch once more.
        return combine.Combination(self.base0.tree, result.tree, result.patch, result.paths,
                                   ((FINAL_TASK, result.paths),))

    async def _refused(self, exc) -> Any:
        self.combine_record = {"status": "refused", "code": exc.code, "message": exc.message}
        await self._record_settled({"event": "combine", "attempt": self.attempt,
                                    **self.combine_record})
        return _stopped("flow.step_failed", f"Garuda did not apply the work of step "
                        f"{self.step_id}: {exc.message}", self.step_id,
                        {"code": exc.code, "detail": exc.message[:500]})

    async def finish(self):
        """Apply the integration copy's work to the workspace once, all or nothing: a stop
        or None. A typed refusal settles with nothing applied; anything else between
        ``applying`` and ``applied`` propagates (the intent then has no receipt, which
        recovery quarantines and never replays)."""
        from garuda.flows import combine
        from garuda.flows.delegate import _reraise_cancellation
        from garuda.flows.engine import FlowStopped, _settled_sync

        try:
            combination = await _settled_sync(self._final_combination)
        except combine.CombineRefused as exc:
            return await self._refused(exc)
        except Exception as exc:  # noqa: BLE001 - nothing is applied yet: a settled stop
            _reraise_cancellation()
            return await self._refused(combine.CombineRefused(
                combine.CONFLICT, f"the work could not be proved ({type(exc).__name__}); "
                "nothing was applied"))
        summary = {"patch_digest": combination.patch_digest, "tree": combination.tree,
                   "paths": len(combination.paths)}
        try:
            self.runner._validate_operation_workspace()
        except FlowStopped as exc:  # a dashboard flow's admitted workspace was replaced
            self.combine_record = {"status": "not_applied", "reason": exc.code}
            return _stopped(exc.code, f"{exc}; nothing was applied", self.step_id)
        self.applying = True
        await self._record({"event": "combine", "status": "applying", "attempt": self.attempt,
                            **summary})
        try:
            await _settled_sync(combine.apply_combination, self.runner.workspace, self.base0,
                                combination)
        except combine.CombineRefused as exc:
            return await self._refused(exc)
        await self._record({"event": "combine", "status": "applied", "attempt": self.attempt,
                            **summary})
        self.combine_record = {"status": "applied", **summary}
        return None


def _why(exc: BaseException) -> str:
    message = getattr(exc, "message", None)
    return f"{exc.code}: {message}" if message and getattr(exc, "code", None) \
        else type(exc).__name__


def _remove_base(path: Path) -> None:
    from garuda.flows.delegate_edit import _remove

    _remove(path)


def _task_record(row: dict) -> dict:
    """A task as the receipt records it."""
    out = {key: row.get(key) for key in ("id", "agent", "role", "runtime", "model", "web",
                                         "status", "reason", "paths", "inputs", "changed",
                                         "session_id")}
    if row.get("changed_total") is not None:
        out["changed_total"] = row["changed_total"]
    if row.get("error"):
        out["error"] = row["error"]
    if isinstance(row.get("refusal"), dict):
        out["refusal"] = row["refusal"]
    if row.get("reused_from") is not None:
        out["reused_from"] = row["reused_from"]
    if row.get("status") == "done" and isinstance(row.get("patch"), dict):
        # What a checked flow's evidence compares the stored patch with (#1242).
        out["patch"] = {key: row["patch"].get(key) for key in ("file", "digest")}
    return out


def _sessions_started(rows: list[dict]) -> int:
    """Sessions an attempt started, from its progress records: one copy each."""
    return sum(1 for row in rows if row.get("event") == "copy"
               and row.get("label") != "integration")


def _round_recorded(rows: list[dict]) -> int:
    """The review round an attempt's progress records say it ran (1 without one, #1240)."""
    start = next((row for row in rows if row.get("event") == "start"), {})
    return start.get("review_round", 1)


def _turns(rows: list[dict]) -> dict[int, dict]:
    """``{turn: {"lead", "tasks": {id: row}, "round": status or None}}`` for every settled
    lead turn in an attempt's progress records (the last record of each wins)."""
    turns: dict[int, dict] = {}
    for row in rows:
        if row.get("event") == "lead" and row.get("status") == "settled" \
                and type(row.get("turn")) is int:
            turns[row["turn"]] = {"lead": row, "tasks": {}, "round": None}
        elif row.get("event") in ("task", "round") and type(row.get("round")) is int \
                and row["round"] in turns:
            if row["event"] == "round":
                turns[row["round"]]["round"] = row.get("status")
            elif isinstance(row.get("id"), str):
                turns[row["round"]]["tasks"][row["id"]] = row
    return turns


def recovered_fields(flow_dir: Path, step: dict, attempt: int) -> dict:
    """What an interrupted attempt's receipt says of its rounds, from its progress
    records (#1237): the same fields as :func:`_attempt`'s receipt, so ``flow show`` and
    ``flow export`` list its tasks. ``{}`` for another step kind or without records;
    never raises."""
    from garuda.flows.delegate import progress_path, read_progress

    if not is_orchestrate(step):
        return {}
    try:
        path = progress_path(flow_dir, step["id"], attempt)
        rows = read_progress(path)
        start = next((row for row in rows if row.get("event") == "start"), None)
        if start is None:
            return {}
        rounds, members, final = [], [], None
        kept = {"turns": 0, "tasks": 0, "sessions": 0}

        def member(label: str, row: dict, status: str) -> None:
            members.append({"role": label, "session_id": row.get("session_id"),
                            "success": status in ("done", "settled"), "status": status,
                            "outputs": []})

        def reused(row: dict, what: str, sessions: int) -> dict:
            if row.get("reused_from") is None:
                return {}
            kept[what] += 1
            kept["sessions"] += sessions
            return {"reused_from": row["reused_from"]}

        for turn, seen in sorted(_turns(rows).items()):
            lead = seen["lead"]
            sessions = lead.get("session_ids") or []
            told = {"turn": turn, "session_ids": sessions, "decision": lead.get("decision"),
                    "retried": bool(lead.get("retried")), **_retry(lead),
                    **reused(lead, "turns", 2 if lead.get("retried") else 1)}
            member(f"lead-{turn}", {"session_id": (sessions or [None])[-1]}, "settled")
            if lead.get("decision") == "summary":
                final = told
                continue
            tasks = []
            for task in lead.get("tasks") or []:
                row = seen["tasks"].get(task["id"])
                if row is None:
                    who = (start.get("agents") or {}).get(task["agent"]) or {}
                    tasks.append(_task_record({**who, **task, "status": "unfinished",
                                               "reason": "the step was interrupted first"}))
                    continue
                tasks.append({**_task_record(row), **reused(row, "tasks", 1)})
                member(task["id"], row, row["status"])
            rounds.append({"round": turn, "lead": told, "tasks": tasks, "combined": None})
        combined = [row for row in rows if row.get("event") == "combine"]
        return {"kind": "orchestrate", "orchestrate": start.get("orchestrate"),
                "rounds": rounds, "final": final, "members": members,
                "sessions": kept["sessions"] + _sessions_started(rows),
                **({"reused": {"from": start["reuses"], **kept}}
                   if type(start.get("reuses")) is int else {}),
                "combine": {"status": combined[-1].get("status")} if combined
                else {"status": "not_applied", "reason": "flow.interrupted"},
                # A reviewed step's own session: a later review reads its baseline (#1240).
                **{key: start[key] for key in ("session_id", "review_round") if key in start},
                "progress": f"progress/{path.name}"}
    except Exception:  # noqa: BLE001 - a record is data: the receipt is written without it
        return {}


async def run(runner, step: dict, done: list, lease, *, attempt: int, prompt_extra=None,
              review_round: dict | None = None) -> dict:
    """Run one attempt of ``step`` (an orchestrate step) and return its receipt; raise its
    stop (after its receipt, when it has an intent).

    With ``review`` (#1240) the engine's review loop calls this once per review round:
    ``review_round`` is ``{"round", "history", "max_rounds"}`` and ``prompt_extra`` the
    findings with the round brief, for the lead only
    (:mod:`garuda.flows.orchestrate_review`)."""
    from garuda.flows import combine, orchestrate_review
    from garuda.flows.delegate import UNCHECKABLE_STOP, _reraise_cancellation
    from garuda.flows.engine import JOURNAL, FlowStopped, _append, _now, _settled_sync
    from garuda.workspace.no_edits import NoEditsGuard

    refusal = run_refusal(runner)
    if refusal is not None:  # every gate asked before the lease; asked again here
        raise FlowStopped(*refusal, step=step["id"])
    plans = session_plans(runner, step)
    work = _Orchestration(runner, step, done, attempt=attempt, plans=plans)
    work.review_round = orchestrate_review.round_of(review_round)
    work.findings = orchestrate_review.round_findings(prompt_extra, work.review_round)
    if work.owned:
        runner._validate_operation_workspace()
        work.lease = lease
    work.inputs = await runner._inputs(step, done)
    work.attached = await runner._attachments(work.inputs, done)
    work.version = version_before = await runner._version_for_flow()
    guard = await _settled_sync(NoEditsGuard, runner.workspace)
    if guard.before is None:
        raise _stopped(UNCHECKABLE_STOP, "the workspace cannot be compared before and after "
                       f"the orchestrate step ({guard.error}); no session was started",
                       step["id"])
    earlier = await _settled_sync(work.earlier_combine, review_round)
    if earlier is not None:
        raise _stopped(COMBINE_RECORDED, f"attempt {earlier} of step {step['id']} started "
                       "writing its agents' work into the workspace, so the step is never run "
                       "again; inspect the workspace (`git status`), then start a new flow: "
                       f"`garuda flow run {runner.name}`", step["id"])
    try:
        work.base0 = await _settled_sync(work.capture_base0)
    except Exception as exc:  # noqa: BLE001 - whatever the workspace holds, a typed stop
        _reraise_cancellation()
        work.cleanup()
        message = exc.message if isinstance(exc, combine.CombineRefused) else type(exc).__name__
        raise _stopped(WORKSPACE_STOP, "the workspace cannot be copied for an orchestrate "
                       f"step: {message}; no session was started", step["id"]) from exc
    if step.get("review"):
        try:
            work.session_id = await _settled_sync(orchestrate_review.begin_session, runner, step,
                                                  attempt)
        except Exception as exc:  # noqa: BLE001 - without a baseline no reviewer sees the work
            _reraise_cancellation()
            work.cleanup()
            raise _stopped(UNCHECKABLE_STOP, "the workspace baseline for the step's session "
                           f"record could not be recorded ({type(exc).__name__}); no session was "
                           "started", step["id"]) from exc
    try:
        await _settled_sync(work.load_earlier)
        if work.owned:
            await _settled_sync(work.gate_history)
        await _settled_sync(_append, runner.dir / JOURNAL,
                            {"event": "intent", "index": step["index"], "step": step["id"],
                             "attempt": attempt, "at": _now()})
        receipt, stop = await _attempt(runner, step, work, guard, version_before, attempt,
                                       lease)
    finally:
        work.cleanup()  # every exit: the copies and the base repositories go
        work.finish_session(False)  # a no-op once the attempt settled it
    if stop is not None:
        raise stop
    return receipt


async def _attempt(runner, step: dict, work: _Orchestration, guard, version_before,
                   attempt: int, lease):
    """The attempt after its intent: the sessions, the apply and the receipt. Raises only
    for a quarantine or what leaves the intent without a receipt."""
    from garuda.flows import measure, stray_changes
    from garuda.flows.delegate import (
        _LaunchError,
        _owned_boundary,
        _Quarantine,
        _reraise_cancellation,
    )
    from garuda.flows.engine import (
        INTERRUPTED_STOP,
        _now,
        _settled_sync,
        _stamp,
        _stop_record,
        _timing,
    )

    started = (_stamp(), time.monotonic())
    await work._record({"event": "start", "attempt": attempt,
                        "orchestrate": json.loads(json.dumps(work.settings)),
                        "base": work.base0.tree, "context": work.context_digest(),
                        "reuses": work.reuse_from,
                        **_silence_record(work.limits, work.plans),
                        **({"session_id": work.session_id} if work.session_id else {}),
                        **({"review_round": work.review_round} if step.get("review") else {}),
                        "agents": {name: {"role": agent["role"], "web": agent["web"],
                                          "runtime": work.plans[agent["role"]].runtime_id,
                                          "model": work.plans[agent["role"]].model_id}
                                   for name, agent in work.agents.items()}})
    try:
        try:
            stop = await work.run()
        except (_Quarantine, _LaunchError):
            raise
        except Exception as exc:  # noqa: BLE001 - nothing a session wrote unsettles the step
            _reraise_cancellation()
            if work.unproved_stop is not None:
                raise _LaunchError(work.unproved_stop) from exc  # an unproved session decides
            stop = _stopped("flow.step_failed", "Garuda could not complete the orchestrate "
                            f"step ({type(exc).__name__}); nothing was applied", step["id"])
    except asyncio.CancelledError:
        # A stop of an owned run (#1242) settles when every session is proved closed and
        # nothing was applied; else the cancellation stands and the intent stays open.
        stop = work.settle_interruption()
        if stop is None:
            raise
    except _LaunchError as exc:
        # The launcher itself failed: the attempt keeps its intent without a receipt.
        if work.unproved_stop is not None and exc.exc is not work.unproved_stop:
            raise work.unproved_stop from exc.exc
        raise exc.exc from exc.exc.__cause__
    except _Quarantine as exc:
        from garuda.flows.engine import StepCleanupUnproved

        if work.owned:
            await lease.stop_heartbeat()  # nothing proves that harness gone
        if isinstance(exc.exc, StepCleanupUnproved):
            stopped = await runner._quarantine_failed_turn(step, attempt, exc.role, exc.exc,
                                                           started)
        else:
            stopped = await runner._quarantine_start_refusal(step, attempt, exc.role, exc.exc,
                                                             started)
        raise stopped from exc.exc
    # Every session has settled: none of them may have touched the flow workspace. Checked
    # whatever the step has to apply: a read-only session may run unconfined (#1239).
    try:
        check = await _settled_sync(guard.check)
    except asyncio.CancelledError:
        interrupted = work.settle_interruption()
        if interrupted is None:
            raise
        check = await _settled_sync(guard.check)
        stop = stop or interrupted
    if not check.unchanged:
        stop = _stopped("flow.no_edits_changed",
                        stray_changes.stop_message(check, runner.workspace,
                                                   runner._stray_next_step()), step["id"])
        work.combine_record = {"status": "not_applied", "reason": "flow.no_edits_changed"}
        await work._record_settled({"event": "withdrawn", "attempt": attempt,
                                    "reason": "flow.no_edits_changed"})
    if stop is None:
        try:
            stop = await work.finish()
        except asyncio.CancelledError:
            stop = work.settle_interruption()
            if stop is None:
                raise
    if stop is not None and work.combine_record is None:
        work.combine_record = {"status": "not_applied", "reason": stop.code}
    if stop is not None and stop.code == INTERRUPTED_STOP:
        await _settled_sync(work.add_unfinished_rounds)
    # From here on nothing may fail in an ordinary way: the work may be applied.
    try:
        version_after = await runner._version_for_flow()
    except Exception:  # noqa: BLE001 - a version is only a freshness check
        _reraise_cancellation()
        version_after = None
    await _settled_sync(work.finish_session, stop is None)
    outputs = [work.summary_ref] if stop is None else []
    if stop is not None:
        for member in work.members:
            member["outputs"] = []
    # An owned attempt's one evidence boundary, after the apply, so it holds the applied
    # work. If it cannot be published the intent keeps no receipt: never replayed.
    boundary = await _owned_boundary(runner, lease, step["id"], attempt) if work.owned else None
    receipt: dict[str, Any] = {
        "index": step["index"], "step": step["id"], "kind": "orchestrate",
        "orchestrate": json.loads(json.dumps(work.settings)), "role": work.lead_plan.role,
        "attempt": attempt, "success": stop is None,
        "inputs": [ref.to_dict() for ref, _ in work.inputs],
        "workspace_version_before": version_before, "recorded_at": _now(),
        "role_plan": work.lead_plan.record(),
        "agent_role_plans": {name: work.plans[agent["role"]].record()
                             for name, agent in work.agents.items()},
        "rounds": work.rounds, "final": work.final, "members": work.members,
        "sessions": work.sessions,
        **({"reused": {"from": work.reuse_from, **work.reused}}
           if work.reuse_from is not None else {}),
        "outputs": outputs, "no_edits": check.record(),
        "source_check": check.record(), "base": {"tree": work.base0.tree},
        "combine": work.combine_record, "progress": f"progress/{work.progress.name}",
        # A reviewed step (#1240): the session holding its baseline, and its round.
        **({"session_id": work.session_id, "review_round": work.review_round}
           if work.session_id else {}),
        **({"limits": work.limits.record()} if work.limits is not None else {}),
        # Only an applied attempt: its message says Garuda applied the accepted work.
        **({"warning": work.warning} if work.warning is not None and stop is None else {}),
        # An owned attempt (#1242): each launched session's proved closure, and the boundary.
        **({"closures": work.closures} if work.owned else {}),
        **({"evidence_boundary": boundary} if boundary is not None else {}),
    }
    receipt["workspace_version_after"] = version_after
    receipt["status"] = "done" if stop is None else "stopped"
    if stop is not None:
        receipt["stop"] = _stop_record(stop, **({"refused": True}
                                                if stop.settled_refusal else {}))
    receipt.update(_timing(started))
    prompt, sizes = work.first_prompt or ("", [])
    try:
        receipt["measure"] = await _settled_sync(
            measure.attempt, runner.store, prompt=prompt, parts=sizes,
            session_ids=[o.session_id for o in work.outcomes if o.session_id],
            duration_ms=receipt.get("duration_ms"), outcomes=work.outcomes)
    except Exception:  # noqa: BLE001 - a measurement never unsettles an applied attempt
        _reraise_cancellation()
    # The one write after the apply: if it fails the intent has no receipt, which
    # recovery quarantines and never replays.
    await runner._record_step_receipt(receipt)
    return receipt, stop


#: The longest summary ``flow run`` prints, in characters.
SUMMARY_PRINT_MAX = 64_000
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f]")


def summary_lines(store, flow_session: str, receipt: dict) -> list[str]:
    """``garuda flow run``'s lines for a done orchestrate attempt: the lead's summary,
    each line indented, control characters removed. ``[]`` when it cannot be read."""
    from garuda.flows import artifacts as art
    from garuda.flows.engine import flow_dir

    if receipt.get("kind") != "orchestrate" or receipt.get("status") != "done":
        return []
    ref = next((o for o in receipt.get("outputs") or []
                if isinstance(o, dict) and o.get("type") == "summary"), None)
    if ref is None:
        return []
    try:
        loaded = art.ArtifactRef.from_dict(ref)
        text = art.load(flow_dir(store, flow_session), loaded,
                        workspace_version=loaded.workspace_version)
    except Exception:  # noqa: BLE001 - printing never fails the command
        return []
    if len(text) > SUMMARY_PRINT_MAX:
        text = text[:SUMMARY_PRINT_MAX] + "\n[cut]"
    text = _CONTROL.sub("", text)
    warning = receipt.get("warning")
    head = [f"[garuda] warning: {_CONTROL.sub('', str(warning.get('message')))[:600]}"] \
        if isinstance(warning, dict) and warning.get("message") else []
    return [*head, f"[garuda] {receipt.get('step')} (attempt {receipt.get('attempt')}) summary:",
            *("  " + line for line in text.splitlines())]


def _cell(value, limit: int) -> str:
    """One bounded line of a recorded value: every control, format, line-separator and
    surrogate character (a file name an agent chose may hold any) shown as ``?``."""
    text = "".join("?" if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Zl", "Zp") else char
                   for char in str(value)[:limit + 1])
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _dicts(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def table_lines(receipt: dict) -> list[str]:
    """``garuda flow show``'s lines for an orchestrate attempt: the task table (round, id,
    agent, runtime/model, status, files changed), why each unfinished task is not done,
    each lead turn that needed its retry and why, the lead's last decision, the sessions
    and what Garuda combined. ``flow show``
    indents every line, so none can start as one of Garuda's own ``[garuda]`` lines."""
    rows, reasons, retries = [], [], []
    codes = {member.get("role"): member.get("reason")
             for member in _dicts(receipt.get("members")) if isinstance(member.get("role"), str)}

    def why(lead: dict) -> str:
        """A retried turn's reason, or, from an older record, its first session's code."""
        return _cell(lead.get("retry_reason") or codes.get(f"lead-{lead.get('turn')}")
                     or "no reason recorded", 300)

    for entry in _dicts(receipt.get("rounds")):
        lead = entry.get("lead")
        if isinstance(lead, dict) and lead.get("retried") is True:
            retries.append(f"lead: turn {_cell(lead.get('turn'), 5)} was retried, its first "
                           f"reply could not be used: {why(lead)}")
        for task in _dicts(entry.get("tasks")):
            name, status = _cell(task.get("id"), 40), _cell(task.get("status"), 12)
            ran = "/".join(_cell(v, 40) for v in (task.get("runtime"), task.get("model")) if v)
            changed = task.get("changed") if isinstance(task.get("changed"), list) else []
            total = task.get("changed_total")
            total = total if type(total) is int else len(changed)
            files = ", ".join(_cell(path, 60) for path in changed[:3])
            files = f"{total}: {files}" if files else "0"
            if total > 3:
                files += f" and {total - 3} more"
            rows.append((_cell(entry.get("round"), 5), name, _cell(task.get("agent"), 32),
                         ran or "-", status + (" (reused)" if task.get("reused_from") is not None
                                               else ""), files))
            if task.get("status") != "done":
                error = f" ({_cell(task['error'], 200)})" if task.get("error") else ""
                reasons.append(f"{name}: {_cell(task.get('reason') or 'no reason recorded', 300)}"
                               + error)
    lines = []
    if rows:
        rows.insert(0, ("round", "task", "agent", "runs on", "status", "files changed"))
        widths = [max(len(row[column]) for row in rows) for column in range(5)]
        lines += ["  ".join([*(cell.ljust(width) for cell, width in zip(row, widths,
                                                                      strict=False)), row[5]])
                  for row in rows]
    lines += reasons + retries
    final, stop = receipt.get("final"), receipt.get("stop")
    if isinstance(final, dict):
        lines.append(("lead: no usable summary, Garuda wrote it, on turn "
                      if final.get("decision") == "garuda_summary" else "lead: summary on turn ")
                     + _cell(final.get("turn"), 5) + (f" (after a retry: {why(final)})"
                                                      if final.get("retried") else ""))
    elif isinstance(stop, dict):
        lines.append(f"lead: no summary ({_cell(stop.get('code'), 60)})")
    if type(receipt.get("sessions")) is int:
        reused = receipt.get("reused")
        lines.append(f"sessions: {receipt['sessions']}" + (
            f" ({_cell(reused.get('sessions'), 5)} reused from attempt "
            f"{_cell(reused.get('from'), 5)})" if isinstance(reused, dict) else ""))
    combined = receipt.get("combine")
    if isinstance(combined, dict):
        if combined.get("status") == "applied":
            lines.append(f"combined: {_cell(combined.get('paths', '?'), 8)} file(s) applied to "
                         "the workspace")
        elif combined.get("status") == "applying":
            lines.append("combined: interrupted while applying; inspect the workspace")
        else:
            why = combined.get("code") or combined.get("reason")
            lines.append("combined: nothing applied" + (f" ({_cell(why, 60)})" if why else ""))
    return lines
