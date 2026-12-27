"""Packaged flows (plan task C.6b, #158; #1135; #1142; #1136; #1241).

Eleven flows ship with Garuda and run by name. Outside the ``delegate`` steps of
``research`` and ``split-build-review``, their scout, planner, reviewer and lead
steps are ``no-edits`` and require Docker confinement when run by an external
harness, as do the external members of a parallel group, which must be
``permissions: readonly`` roles:

- ``plan-only`` — scout, then planner: a plan, no changes;
- ``pair`` — coder, reviewed by reviewer (up to three rounds);
- ``plan-build-review`` — planner, then coder reviewed by reviewer; the
  reviewer receives the plan and the patch;
- ``research`` — one ``delegate`` step: a ``lead`` plans and delegates web research
  to parallel ``researcher`` sessions and summarizes their notes, then a ``citer``
  session adds citations from the notes to the summary. Every session runs on the
  host under the delegate step's guardrail (:mod:`garuda.flows.delegate`), never in
  Docker;
- ``scout-plan-build-review`` — scout, planner, then coder reviewed by reviewer;
  the reviewer receives the plan and the patch;
- ``reviewed-plan`` — scout, then planner reviewed by reviewer (up to three
  rounds); changes nothing;
- ``dual-review`` — ``reviewer`` and ``second-reviewer`` in parallel on one
  snapshot of the workspace, then ``lead`` merges their findings; changes nothing;
- ``team-build`` — planner, coder, ``qa`` and ``second-reviewer`` in parallel,
  then the coder fixes their findings, reviewed by reviewer once
  (``max_rounds: 0``): a second fix would read findings about an earlier
  workspace, which inputs refuse (``flow.input_stale``);
- ``gated-build`` — planner, a person signs off on the plan (a ``signoff``
  step, :mod:`garuda.flows.signoff`), then coder reviewed by reviewer; the
  reviewer receives the plan and the patch;
- ``split-build-review`` — one ``delegate`` step with ``mode: edit``
  (:mod:`garuda.flows.delegate_edit`): a ``lead`` splits the task into parts
  with separate paths, up to three ``coder`` workers edit their own copies at
  once and Garuda combines their changes; reviewed by reviewer (up to two
  rounds, ``max_rounds: 1``). A request for changes reruns the whole step on
  top of the applied work: the lead plans again with the findings and new
  workers edit. The reviewer must be independent of both the lead and the
  worker (``flow.review_not_independent``). Its packet covers every round's
  changes. One fix round, not two as in ``pair``: a round reruns the lead and
  every worker, up to ``max_workers + 4`` sessions, so the step runs at most
  14 sessions and the reviewer 2;
- ``orchestrate`` — one ``orchestrate`` step (:mod:`garuda.flows.orchestrate`): a
  ``lead`` decides turn by turn which of three agents (``coder``, ``tester`` and
  ``writer``, all on the ``coder`` role) does what, up to three rounds of three
  tasks, and Garuda applies the accepted changes once; reviewed by reviewer (up
  to two rounds, ``max_rounds: 1``), who must be independent of both roles.

``dual-review`` and ``team-build`` contain a parallel group, which runs checked or
from the dashboard only with ``approvals.owned_shapes: true`` (#1207). ``research`` and ``split-build-review`` contain a
delegate step, which runs checked or from the dashboard only with
``approvals.owned_delegate: true`` (#1172; ``flow.delegate_verification_unavailable``
otherwise), ``split-build-review`` also needing ``approvals.parallel_edits``.
``garuda init`` proposes none of ``lead``, ``second-reviewer`` and ``qa``;
``garuda init --flows NAME,...`` proposes them, and the settings below, for
the flows named (#1173).

``gated-build`` runs only with ``approvals.signoff_steps: true``, which is off
unless set. The packaged definition is never part of the loaded configuration,
so its ``signoff`` step does not make a user file invalid while the setting is
off (``config.signoff_disabled`` checks configured flows only); instead
``garuda flow run gated-build`` refuses before any session starts
(``flow.signoff_disabled``), ``garuda flow list`` says it needs the setting
(:func:`needed_settings`), ``garuda init`` does not copy it (``--flows gated-build``
turns the setting on and does), and a dashboard
start refuses it (``flow.signoff_unsupported``). ``split-build-review`` is
handled the same way for ``approvals.parallel_edits``: ``config.parallel_edits_disabled``
checks configured flows only, ``garuda flow run split-build-review`` refuses before
any session (``flow.parallel_edits_disabled``), ``garuda flow list`` says it
needs the setting, and ``garuda init`` does not copy it (``--flows split-build-review``
turns the setting on and does). ``orchestrate`` needs ``flows: {orchestrate: true}``
in the user-level ``settings.yaml``, not in ``garuda.yaml``: while it is off,
``garuda flow run orchestrate`` refuses before any session
(``flow.orchestrate_disabled``), ``garuda flow list`` says it needs the setting, and
``garuda init --flows orchestrate`` proposes its roles, names the setting (init never
writes ``settings.yaml``) and copies the flow only once it is on.

A flow of the same name in your ``garuda.yaml`` replaces a packaged one.
``garuda flow list`` lists them all; ``garuda config show --flow NAME`` prints one
to copy. A packaged flow names
roles you define; running one whose roles are missing refuses and lists them.
"""

from __future__ import annotations

from garuda.config import garuda_yaml as gy

TEXT = """\
version: 1
flows:
  plan-only:
    description: A read-only look at the task, then a plan. Changes nothing.
    steps:
      - {id: scout, role: scout, write_policy: no-edits, outputs: [notes]}
      - {id: plan, role: planner, write_policy: no-edits, inputs: [notes], outputs: [plan]}
  pair:
    description: A coder and an independent reviewer, up to three rounds.
    steps:
      - {id: build, role: coder, outputs: [patch], review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
  plan-build-review:
    description: A plan, an implementation, and an independent review of it.
    steps:
      - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
      - {id: build, role: coder, inputs: [plan], outputs: [patch],
         review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
  research:
    description: A lead researcher delegates to parallel subagents, then a citation pass.
    steps:
      - {id: research, outputs: [notes, summary],
         delegate: {lead: lead, worker: researcher, citer: citer, max_workers: 4, max_rounds: 2}}
  scout-plan-build-review:
    description: A read-only look, a plan, an implementation, and an independent review.
    steps:
      - {id: scout, role: scout, write_policy: no-edits, outputs: [notes]}
      - {id: plan, role: planner, write_policy: no-edits, inputs: [notes], outputs: [plan]}
      - {id: build, role: coder, inputs: [plan], outputs: [patch],
         review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
  reviewed-plan:
    description: A read-only look, then a plan that an independent reviewer checks. Changes nothing.
    steps:
      - {id: scout, role: scout, write_policy: no-edits, outputs: [notes]}
      - {id: plan, role: planner, write_policy: no-edits, inputs: [notes], outputs: [plan],
         review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [notes, plan], outputs: [review]}
  dual-review:
    description: Two independent reviewers read the workspace at once; a lead merges their findings. Changes nothing.
    steps:
      - {id: reviews, parallel: [reviewer, second-reviewer], outputs: [findings]}
      - {id: merge, role: lead, write_policy: no-edits, inputs: [findings], outputs: [summary]}
  team-build:
    description: A plan, an implementation, a parallel QA and second review, fixes, and a final independent review.
    steps:
      - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
      - {id: build, role: coder, inputs: [plan], outputs: [patch]}
      - {id: audit, parallel: [qa, second-reviewer], inputs: [plan, patch], outputs: [findings]}
      - {id: fix, role: coder, inputs: [plan, patch, findings], outputs: [patch],
         review: {by: reviewer, max_rounds: 0}}
      - {id: review, role: reviewer, write_policy: no-edits,
         inputs: [plan, {type: patch, from: fix}], outputs: [review]}
  gated-build:
    description: A plan you sign off on, then an implementation and an independent review.
    steps:
      - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
      - {id: approve, signoff: {artifact: plan, timeout_min: 1440, max_rounds: 2}}
      - {id: build, role: coder, inputs: [plan], outputs: [patch],
         review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [plan, patch], outputs: [review]}
  split-build-review:
    description: A lead splits the task into parts with separate paths, coders edit them at once, and an independent reviewer reviews the result (up to two rounds).
    steps:
      - {id: build, outputs: [notes, patch],
         delegate: {mode: edit, lead: lead, worker: coder, max_workers: 3},
         review: {by: reviewer, max_rounds: 1}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
  orchestrate:
    description: A lead decides turn by turn which agent does what, Garuda applies the accepted changes once, and an independent reviewer reviews them (up to two rounds).
    steps:
      - id: solve
        orchestrate:
          lead: lead
          agents:
            coder: "Writes and changes code. Touch only the files you are given."
            tester: {role: coder, prompt: "Writes tests and runs them. Report every failure with its output."}
            writer: {role: coder, prompt: "Updates the README and the docs to match the change."}
          max_rounds: 3
          max_parallel: 3
        review: {by: reviewer, max_rounds: 1}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [summary], outputs: [review]}
"""

FLOWS: dict[str, dict] = gy.load_text(TEXT)["flows"]

#: Earlier packaged definitions, by name. A checked flow binds the digest of
#: its definition into its saved check request; resuming one started under an
#: earlier Garuda must keep the definition it started with (#818).
_PREVIOUS_TEXT = """\
version: 1
flows:
  plan-build-review:
    description: A plan, an implementation, and an independent review of it.
    steps:
      - {id: plan, role: planner, write_policy: no-edits, outputs: [plan]}
      - {id: build, role: coder, inputs: [plan], outputs: [patch],
         review: {by: reviewer, max_rounds: 2}}
      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], outputs: [review]}
"""

PREVIOUS: dict[str, list[dict]] = {
    name: [flow] for name, flow in gy.load_text(_PREVIOUS_TEXT)["flows"].items()}


def available(resolved) -> dict[str, tuple[dict, str]]:
    """``{name: (flow, source)}``: packaged flows, replaced by same-name configured ones."""
    out = {name: (flow, gy.PACKAGE) for name, flow in FLOWS.items()}
    if resolved is not None:
        for name, flow in resolved.config.get("flows", {}).items():
            out[name] = (flow, resolved.provenance.get(f"flows.{name}", gy.USER))
    return out


#: ``garuda flow list`` labels for where a flow comes from.
SOURCE_LABELS = {gy.PACKAGE: "packaged", gy.USER: "user", gy.PROJECT: "project"}


def listing(resolved) -> list[dict]:
    """One row per available flow, by name: what ``garuda flow list`` prints."""
    rows = []
    for name, (flow, source) in sorted(available(resolved).items()):
        rows.append({"name": name, "source": SOURCE_LABELS.get(source, source),
                     "description": flow.get("description"),
                     "steps": len(flow.get("steps", [])),
                     "roles": required_roles(flow),
                     "missing_roles": missing_roles(flow, resolved)})
        settings = needed_settings(flow, resolved)
        if settings:
            rows[-1]["settings"] = settings
    return rows


def _orchestrate_on(_config) -> bool:
    from garuda.flows import orchestrate

    return orchestrate.enabled()


#: Settings read from the user-level ``settings.yaml``, not from ``garuda.yaml``.
SETTINGS_YAML = frozenset({"flows.orchestrate"})
#: The settings a step can need beyond its roles, in the order ``garuda flow list``
#: prints them: ``(setting, whether a step needs it, whether a configuration has it on)``.
#: Each is off unless set true in the user ``garuda.yaml`` (:data:`SETTINGS_YAML`: in the
#: user-level ``settings.yaml``).
STEP_SETTINGS = (
    ("approvals.signoff_steps", lambda step: "signoff" in step, gy.signoff_steps_enabled),
    ("approvals.parallel_edits", gy.is_edit_delegate, gy.parallel_edits_enabled),
    ("flows.orchestrate", gy.is_orchestrate, _orchestrate_on),
)


def needed_settings(flow: dict, resolved) -> dict[str, bool]:
    """``{setting: on}`` for the settings ``flow`` needs beyond its roles (#1142, #1136, #1241).

    A ``signoff`` step runs only with ``approvals.signoff_steps: true`` and a
    ``delegate`` step with ``mode: edit`` only with ``approvals.parallel_edits:
    true``. While one is off, ``garuda flow run`` refuses the flow before any
    session (``flow.signoff_disabled``, ``flow.parallel_edits_disabled``). An
    ``orchestrate`` step needs ``flows.orchestrate`` (``flow.orchestrate_disabled``).
    """
    config = resolved.config if resolved else None
    steps = flow.get("steps", [])
    return {setting: enabled(config) for setting, needs, enabled in STEP_SETTINGS
            if any(needs(step) for step in steps)}


def required_roles(flow: dict) -> list[str]:
    roles = []
    for step in flow["steps"]:
        for name in gy.step_roles(step):
            if name not in roles:
                roles.append(name)
    return roles


def missing_roles(flow: dict, resolved) -> list[str]:
    defined = set((resolved.config.get("roles", {}) if resolved else {}))
    return [r for r in required_roles(flow) if r not in defined]


def roles_fix(name: str) -> str:
    """How to define the roles the flow ``name`` misses. `garuda init` alone proposes only
    the four base roles, so a packaged flow's command names the flow; it writes a whole new
    file, which a user with roles of their own must know before running it."""
    if name not in FLOWS:
        return "add them under `roles:` in your garuda.yaml"
    return (f"`garuda init --flows {name}` proposes them, and on a yes replaces your garuda.yaml "
            "(the old file is kept as a backup); or add them under `roles:` yourself")


def recorded(name: str, flow: dict, source: str, flow_digest) -> dict:
    """The packaged definition a checked flow recorded when it started.

    ``flow_digest`` is the definition digest saved in the flow's check
    request. A packaged flow whose current definition no longer matches it
    resumes with the earlier packaged definition that does; anything else
    (a configured flow, or no match) is returned unchanged, so the engine's
    own comparison still refuses a changed definition.
    """
    from garuda.core.acceptance_records import digest

    if source != gy.PACKAGE or digest(flow) == flow_digest:
        return flow
    return next((old for old in PREVIOUS.get(name, []) if digest(old) == flow_digest), flow)


def shown(name: str, resolved) -> dict:
    """``show`` as data for ``config show --flow NAME --json``; ``KeyError`` when unknown."""
    flows = available(resolved)
    if name not in flows:
        raise KeyError(name)
    flow, source = flows[name]
    return {"name": name, "source": source, "roles": required_roles(flow), "flow": flow}


def show(name: str, resolved) -> str:
    flows = available(resolved)
    if name not in flows:
        raise KeyError(name)
    flow, source = flows[name]
    header = f"# flow {name} ({source}); roles it needs: {', '.join(required_roles(flow))}\n"
    return header + gy.dump({"flows": {name: flow}})
