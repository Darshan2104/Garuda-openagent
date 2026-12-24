"""Advice about a valid but weak flow (#1208).

Advice is not an error. It never changes an exit code, never refuses a flow
and never changes a flow's definition or digest. It is computed at config time
only (``garuda config check``); the engine never reads it. The rules are pure:
they read a normalized flow and the effective roles and return findings.

======================================  ====================================
code                                    meaning
======================================  ====================================
``advice.edit_unchecked``               a step may edit and nothing after it
                                        reviews or checks the result
``advice.no_silence_limit``             an external harness step has no
                                        silence limit and no deadline
``advice.output_unread``                a patch, findings or review that no
                                        later step reads
``advice.input_by_position``            a plain plan or patch input with
                                        several earlier producers
``advice.review_not_independent``       a review set to ``independent: false``
``advice.retry_keeps_edits``            retries of an editing step without a
                                        worktree keep the failed edits
======================================  ====================================
"""

from __future__ import annotations

from garuda.config import garuda_yaml as gy

CODES: dict[str, str] = {
    "advice.edit_unchecked": "a step may edit and nothing after it reviews or checks the result",
    "advice.no_silence_limit": "an external harness step has no silence limit and no deadline",
    "advice.output_unread": "a patch, findings or review output that no later step reads",
    "advice.input_by_position": "a plain plan or patch input with several earlier producers",
    "advice.review_not_independent": "a review that may run on the same harness and model",
    "advice.retry_keeps_edits": "a retried editing step keeps a failed attempt's edits",
}
_ORDER = {code: n for n, code in enumerate(CODES)}
RENDER_LIMIT = 1200
_UNREAD_TYPES = ("patch", "findings", "review")


def _spec(roles, name) -> dict:
    spec = roles.get(name) if isinstance(roles, dict) else None
    return spec if isinstance(spec, dict) else {}


def may_edit(step: dict, roles: dict) -> bool:
    """Whether ``step`` may edit the workspace; the engine's rule, restated."""
    if "check" in step or "signoff" in step or "parallel" in step:
        return False
    if "delegate" in step:
        return gy.is_edit_delegate(step)
    if "orchestrate" in step:
        return True  # its agents' changes are applied to the workspace (#1234)
    if not step.get("role"):
        return False
    spec = _spec(roles, step["role"])
    if "no-edits" in (step.get("write_policy"), spec.get("write_policy")):
        return False
    return spec.get("permissions") != "readonly"


def protections_on() -> bool:
    """Whether the user-level ``flows.protections`` switch is on (#1203)."""
    try:
        from garuda.flows import protections
    except ImportError:
        return False
    try:
        return protections.enabled() is True
    except Exception:
        return False


def protections_available() -> bool:
    """Whether this Garuda has the ``flows.protections`` setting (#1203), so the
    silence advice may suggest it. Looks the module up without importing it."""
    from importlib.util import find_spec

    try:
        return find_spec("garuda.flows.protections") is not None
    except (ImportError, ValueError):
        return False


def printable(text: str, limit: int = 300) -> str:
    """``text`` made safe for one terminal line: only 0x20-0x7e survive, every
    other character becomes a visible escape; cut to ``limit`` with ``...``."""
    out = []
    for char in str(text):
        code = ord(char)
        if 0x20 <= code <= 0x7E:
            out.append(char)
        elif code < 0x100:
            out.append(f"\\x{code:02x}")
        elif code < 0x10000:
            out.append(f"\\u{code:04x}")
        else:
            out.append(f"\\U{code:08x}")
    result = "".join(out)
    if len(result) > limit:
        result = result[:max(limit - 3, 0)] + "..."
    return result


def render(item: dict) -> str:
    """One terminal line for a finding; every value passes through ``printable``."""
    return printable(f"[advice] flow {item['flow']}, step {item['step']}: {item['detail']} "
                     f"Fix: {item['fix']} ({item['code']})", RENDER_LIMIT)


def _routes(step: dict) -> list:
    routes = step.get("on_result")
    return list(routes.values()) if isinstance(routes, dict) else []


def _reachable_after(steps: list[dict], i: int) -> set[int]:
    """Indices of steps that may run after step ``i``: every later step, and
    every ``on_result`` target of ``i`` or of a step already reachable
    (transitively; a loop can include indices <= ``i``)."""
    by_id = {s["id"]: n for n, s in enumerate(steps)}
    seen = set(range(i + 1, len(steps)))
    work = [i, *seen]
    while work:
        for target in _routes(steps[work.pop()]):
            n = by_id.get(target)
            if n is not None and n not in seen:
                seen.add(n)
                work.append(n)
    return seen


def _own_roles(step: dict) -> list[str]:
    delegate = step.get("delegate") if isinstance(step.get("delegate"), dict) else {}
    names = [step.get("role"), *(step.get("parallel") or []),
             *(delegate.get(key) for key in ("lead", "worker", "citer"))]
    if gy.is_orchestrate(step):
        # An orchestrate step's lead and agent roles (#1234), not its reviewer.
        names += [r for r in gy.step_roles(step) if r != (step.get("review") or {}).get("by")]
    out: list[str] = []
    for name in names:
        if name and name not in out:
            out.append(name)
    return out


def _edit_unchecked(steps, i, roles, checks_configured, confined_copies=False, harnesses=None):
    step = steps[i]
    if checks_configured or not may_edit(step, roles) or step.get("review"):
        return []
    for n in _reachable_after(steps, i):
        if steps[n].get("review") or "check" in steps[n]:
            return []
    last = steps[-1].get("role")
    if gy.is_orchestrate(step):
        from garuda.flows import orchestrate

        # No write_policy: the step refuses it. A checked run (#1242) refuses a member
        # that is read-only on an external harness without a confinement image (#1253) and
        # approvals.confined_copies: --check and checks: are named only without.
        own = _own_roles(step)
        checkable = not confined_copies and not any(
            orchestrate.owned_member_problem(None, _spec(roles, name), harnesses) for name in own)
        if last in own:
            last = None  # a step cannot review itself
        return [("advice.edit_unchecked",
                 "this step may edit and nothing after it reviews or checks the result"
                 + (" (a --check on garuda flow run would also cover it, but config check "
                    "cannot see the command line)." if checkable else "."),
                 f"add review: {{by: {last or '<a reviewer role>'}}} on the step (the role of the "
                 "flow's last step, with outputs: [review]), or a later check step"
                 + (", or checks: in garuda.yaml." if checkable else "."))]
    reviewer = f"review: {{by: {last}}}" if last else "review: {by: <a reviewer role>}"
    return [("advice.edit_unchecked",
             "this step may edit and nothing after it reviews or checks the result "
             "(a --check on garuda flow run would also cover it, but config check "
             "cannot see the command line).",
             f"add {reviewer} on the step, a later check step, or checks: in garuda.yaml "
             "(and write_policy: no-edits if the step need not edit).")]


def _no_silence_limit(flow, step, external):
    if "long_run" in step or "long_run" in flow:
        return []
    limits = {**(flow.get("limits") or {}), **(step.get("limits") or {})}
    if any(limits.get(key) is not None
           for key in ("silence_min", "tool_silence_min", "deadline_min")):
        return []
    named = [r for r in _own_roles(step) if r in external]
    if not named:
        return []
    return [("advice.no_silence_limit",
             f"external role {', '.join(named)} runs here with no silence limit or deadline; "
             "a harness that hangs keeps the flow waiting with nothing to stop it.",
             "add limits: {silence_min: 30} (or a deadline_min) on the step or the flow"
             + (", or flows: {protections: true} in the user-level settings.yaml."
                if protections_available() else "."))]


def _output_unread(steps, i):
    step = steps[i]
    if i == len(steps) - 1:
        return []
    later = _reachable_after(steps, i) - {i}
    out = []
    for kind in _UNREAD_TYPES:
        if kind not in (step.get("outputs") or []):
            continue
        read = False
        for n in later:
            for entry in steps[n].get("inputs") or []:
                typ, src, member = gy.input_source(entry)
                if typ == kind and (src is None or (src == step["id"] and member is None)
                                    or src == step["id"]):
                    read = True
        if not read:
            out.append(("advice.output_unread",
                        f"nothing reads its {kind}, so the work that made it is not used.",
                        f"add {kind} to a later step's inputs, or remove it from outputs."))
    return out


def _input_by_position(steps, j):
    out = []
    plain = [e for e in steps[j].get("inputs") or [] if isinstance(e, str)]
    for kind in ("plan", "patch"):
        if kind not in plain:
            continue
        producers = [s["id"] for s in steps[:j] if kind in (s.get("outputs") or [])]
        if len(producers) >= 2:
            out.append(("advice.input_by_position",
                        f"its plain {kind} input is the latest one by position; "
                        f"{', '.join(producers)} all output {kind}.",
                        f"use inputs: [{{type: {kind}, from: {producers[-1]}}}] "
                        "to name the producer."))
    return out


def _not_independent(step):
    review = step.get("review")
    if isinstance(review, dict) and review.get("independent") is False:
        return [("advice.review_not_independent",
                 "the reviewer may run on the same harness and model as the step it "
                 "reviews (or a fallback or a role it consults), so the review is not "
                 "independent.",
                 "remove independent: false and give the reviewer role another harness "
                 "or model.")]
    return []


def _retry_keeps_edits(flow, step, roles):
    retries = step.get("retries")
    if (isinstance(retries, int) and retries >= 1 and may_edit(step, roles)
            and flow.get("isolation") != "worktree"):
        return [("advice.retry_keeps_edits",
                 "a failed attempt's edits stay in your checkout and the next attempt starts "
                 "on top of them (config check cannot see a garuda flow run --isolation "
                 "worktree).",
                 "add isolation: worktree on the flow, write_policy: no-edits if the step "
                 "need not edit, or drop retries.")]
    return []


def advise(name: str, flow: dict, *, roles: dict, external_roles,
           checks_configured: bool, protections_on: bool,
           confined_copies: bool = False, harnesses: dict | None = None) -> list[dict]:
    """Findings for one normalized flow, ordered by step index then ``CODES``.

    Reads ``flow``, ``roles`` and ``harnesses`` only; nothing is written to either.
    """
    steps = gy.effective_flow_steps(flow)
    external = set(external_roles or ())
    found = []
    for i, step in enumerate(steps):
        hits = []
        hits += _edit_unchecked(steps, i, roles, checks_configured, confined_copies, harnesses)
        if not protections_on:
            hits += _no_silence_limit(flow, step, external)
        hits += _output_unread(steps, i)
        hits += _input_by_position(steps, i)
        hits += _not_independent(step)
        hits += _retry_keeps_edits(flow, step, roles)
        hits.sort(key=lambda h: _ORDER[h[0]])
        found += [{"code": code, "flow": name, "step": step["id"], "detail": detail, "fix": fix}
                  for code, detail, fix in hits]
    return found
