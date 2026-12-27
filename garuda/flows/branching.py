"""Branch on a step result, with a required loop limit (#1054).

A flow step may name the step to run next for a result Garuda measured itself::

    - id: check
      role: tester
      on_result: {flow.step_failed: fix}
      max_hops: 2
    - id: fix
      role: coder
      on_result: {done: check}

**Results** are ``done`` (the attempt settled with a done receipt) and the
stop codes a step's own ``retries`` would retry (:data:`ROUTABLE_STOPS`), taken
from the attempt's settled receipt, never from anything the agent says.

**Main line**: steps run in list order, skipping *branch steps* (the target of
a non-``done`` route), which run only when routed to, and the terminal reviewer
of a reviewed flow, which runs only inside its review loop. A ``done`` result
without a ``done`` route continues at the next main-line step after the step;
the flow ends when there is none.

**Loops**: ``max_hops`` limits how many times a step's routes are taken in one
flow. Every cycle must pass through a step that declares it, and the end must
be reachable from every step along ``done`` results; both are proved when the
configuration loads (:func:`validate`).

**Check steps** (#1138): a step ``{id, check: {run, ...}}`` runs a command and
launches no agent. Its results are ``check.passed`` (exit 0) and
``check.failed`` (any other exit), measured by Garuda; ``check.passed`` plays
the part ``done`` plays for an agent step. A flow with a check step is a
branching flow (:func:`uses_branching`). It may have an ``orchestrate`` step (#1240)
on its main line, which no route leads back to (:func:`_orchestrate_once`).

Off unless the user-level ``settings.yaml`` sets ``flows: {branching: true}``
(and ``check_steps: true`` for a check step); read from the global settings
file only, never from a project file.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

SETTINGS_KEY = "flows"
#: The keys of the global ``flows`` entry this module validates (each must be in
#: :data:`~garuda.config.agent_home.FLOWS_SETTING_KEYS`).
_FIELDS = ("branching", "check_steps")
#: The upper bound of a step's ``max_hops`` (as ``retries``).
MAX_HOPS = 10
DONE = "done"
#: A step's own failure or unusable output: the stops ``retries`` would retry.
#: Refusals, no-edits violations, interruptions, liveness and quota stops never route.
ROUTABLE_STOPS = frozenset({"flow.step_failed", "flow.output_missing", "flow.artifact_too_large",
                            "flow.artifact_malformed", "flow.step_cut_off"})
RESULTS = frozenset({DONE}) | ROUTABLE_STOPS
#: A check step's results (#1138): its command's exit status, measured by Garuda.
CHECK_PASSED = "check.passed"
CHECK_FAILED = "check.failed"
CHECK_RESULTS = frozenset({CHECK_PASSED, CHECK_FAILED})
CHECK_DISABLED_STOP = "flow.check_steps_disabled"
#: ``check.failed`` with no route: the flow stops after the attempt's receipt.
CHECK_FAILED_STOP = "flow.check_failed"
DISABLED_STOP = "flow.branching_disabled"
UNSUPPORTED_STOP = "flow.branching_unsupported"
MAX_HOPS_STOP = "flow.max_hops_reached"
STATE_INVALID_STOP = "flow.branch_state_invalid"
#: Load-time refusal of ``on_result`` in a flow with a sign-off step (#1053): a
#: route could skip the sign-off or re-run its producer after the approval, and
#: a rejection reruns the producer outside the branch path and its hop counts.
SIGNOFF_UNSUPPORTED_CODE = "config.branching_signoff_unsupported"
_UNSUPPORTED = ("{} not supported in checked flows, dashboard or owned "
                "starts, run parents or quota-recovered flows (their evidence and "
                "checkpoints assume steps run in list order); run the flow with "
                "`garuda flow run` without checks")
UNSUPPORTED_MESSAGE = _UNSUPPORTED.format("on_result branching is") + (
    ". A checked or dashboard flow runs it with approvals.owned_shapes: true in your user "
    "garuda.yaml")
#: The same refusal for a flow with a check step (#1138), which no setting admits.
CHECK_UNSUPPORTED_MESSAGE = _UNSUPPORTED.format("on_result branching and check steps are")


def unsupported_message(steps) -> str:
    """The ``flow.branching_unsupported`` text; #1054's wording unless a check step is present."""
    return (CHECK_UNSUPPORTED_MESSAGE if any(is_check(s) for s in steps)
            else UNSUPPORTED_MESSAGE)
STATE_VERSION = 1


def parse_flows_settings(raw) -> dict:
    """Validate the global ``flows`` entry; absent or null is both settings off.

    Only ``branching`` and ``check_steps`` (#1138) are checked here; other
    features' keys under the same entry
    (:data:`~garuda.config.agent_home.FLOWS_SETTING_KEYS`) are left to them, and a
    key no feature reads is reported.
    """
    from garuda.config.agent_home import FLOWS_SETTING_KEYS

    if raw is None:
        return {"branching": False, "check_steps": False}
    if not isinstance(raw, dict):
        raise ValueError("must be a mapping, for example {branching: true}")
    unknown = sorted(str(k) for k in raw if k not in FLOWS_SETTING_KEYS)
    if unknown:
        known = ", ".join(sorted(FLOWS_SETTING_KEYS))
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; known keys are {known}")
    out = {}
    for name in _FIELDS:
        value = raw.get(name, False)
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be true or false")
        out[name] = value
    return out


def _read_raw():
    """The global ``flows`` value; a plain read of the user-level settings file."""
    import yaml

    from garuda.config.agent_home import global_settings_path

    path = Path(global_settings_path())
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("global settings must be a mapping")
    return data.get(SETTINGS_KEY)


def _setting(name: str) -> bool:
    try:
        return parse_flows_settings(_read_raw())[name]
    except Exception as exc:  # noqa: BLE001 - an invalid setting is off, never a crash
        logger.warning("flows: ignored an invalid flows setting: %s", str(exc)[:200])
        return False


def enabled() -> bool:
    """Whether ``flows.branching`` is on. Unreadable or invalid is off (fail closed)."""
    return _setting("branching")


def check_steps_enabled() -> bool:
    """Whether ``flows.check_steps`` is on (#1138). Unreadable or invalid is off."""
    return _setting("check_steps")


def is_check(step) -> bool:
    return "check" in step


def uses_branching(steps) -> bool:
    """A flow that routes on results, or has a check step (always run as a branching flow)."""
    return any("on_result" in step or "check" in step for step in steps)


def success(step) -> str:
    """The result that continues on the main line: ``check.passed`` for a check step."""
    return CHECK_PASSED if is_check(step) else DONE


def is_success(result) -> bool:
    return result in (DONE, CHECK_PASSED)


def terminal_reviewer(steps) -> str | None:
    """The id of a reviewed flow's terminal reviewer (its last step), else ``None``."""
    return steps[-1]["id"] if any(step.get("review") for step in steps) else None


def branch_steps(steps) -> set[str]:
    """Steps that run only when routed to: the targets of a non-success route."""
    return {target for step in steps
            for result, target in (step.get("on_result") or {}).items()
            if result != success(step)}


def main_successor(steps, index: int) -> str | None:
    """The next main-line step after ``steps[index]`` in list order, or ``None`` (the end)."""
    skip = branch_steps(steps) | {terminal_reviewer(steps)}
    return next((s["id"] for s in steps[index + 1:] if s["id"] not in skip), None)


def first_step(steps) -> str | None:
    """Where a branching flow starts: its first step (never a branch step, see validate)."""
    return steps[0]["id"] if steps else None


def done_next(steps, step: dict) -> str | None:
    """Where a success result goes: its route, else the main-line successor."""
    routes = step.get("on_result") or {}
    if success(step) in routes:
        return routes[success(step)]
    return main_successor(steps, step["index"])


def validate(steps, *, path: str, fail) -> None:
    """Refuse a branch graph the engine could not run to an end (``fail(path, message)``).

    ``steps`` are effective steps (ids and indexes frozen). A no-op for a flow
    without ``on_result``, ``max_hops`` or a check step.
    """
    if not any("on_result" in s or "max_hops" in s or is_check(s) for s in steps):
        return
    ids = {s["id"]: s for s in steps}
    terminal = terminal_reviewer(steps)
    branched = uses_branching(steps)
    reviewed = any(s.get("review") for s in steps)
    # #1054's wording unless the flow has a check step.
    uses = "on_result or check steps" if any(is_check(s) for s in steps) else "on_result"
    for i, step in enumerate(steps):
        at = f"{path}[{i}]"
        if "max_hops" in step and "on_result" not in step:
            fail(f"{at}.max_hops", "applies only to a step with on_result")
        if branched and ("parallel" in step or "delegate" in step):
            fail(at, f"a flow that uses {uses} cannot have parallel or delegate steps yet")
        if branched and "orchestrate" in step and not any(is_check(s) for s in steps):
            fail(at, f"a flow that uses {uses} cannot have orchestrate steps yet, except with a "
                 "check step; use two flows")
        if branched and "signoff" in step:
            fail(f"{at}.signoff", f"a flow that uses {uses} cannot have signoff steps yet (a "
                 "route could skip the sign-off or re-run the step it approved); use two flows",
                 code=SIGNOFF_UNSUPPORTED_CODE)
        if is_check(step) and reviewed:
            fail(f"{at}.check", "a reviewed flow cannot have a check step yet; use two flows")
        routes = step.get("on_result")
        if routes is None:
            continue
        if step.get("retries"):
            fail(f"{at}.on_result", "a step cannot set both on_result and retries")
        if step.get("review"):
            fail(f"{at}.on_result", "a reviewed step cannot route yet; route to it instead")
        if step["id"] == terminal:
            fail(f"{at}.on_result", "the terminal reviewer of a reviewed flow cannot route")
        allowed = CHECK_RESULTS if is_check(step) else RESULTS
        for result, target in routes.items():
            where = f"{at}.on_result.{result}"
            if result not in allowed:
                fail(where, f"unknown result {result!r}"
                     + (" for a check step" if is_check(step) else "")
                     + f"; use one of {', '.join(sorted(allowed))}")
            if target not in ids:
                fail(where, f"no step {target!r} in this flow (steps: {', '.join(ids)})")
            if target == step["id"]:
                fail(where, "a step cannot route to itself; use retries")
            if target == terminal:
                fail(where, "the terminal reviewer runs only inside its review loop")
    if not branched:
        return
    branch = branch_steps(steps)
    if steps[0]["id"] in branch:
        fail(f"{path}[0]", "the first step cannot be a branch step (a non-done route target)")
    for i, step in enumerate(steps):
        if step["id"] in branch and step.get("review"):
            fail(f"{path}[{i}]", "a reviewed step cannot be a branch step; route to it with done")
    nodes = [s for s in steps if s["id"] != terminal]
    every: dict[str, set] = {}
    on_done: dict[str, str | None] = {}
    counted: dict[str, set] = {}
    for step in nodes:
        routes = step.get("on_result") or {}
        on_done[step["id"]] = done_next(steps, step)
        edges = {on_done[step["id"]]} | {t for r, t in routes.items() if r != success(step)}
        every[step["id"]] = edges
        # Routes of a step with max_hops are bounded; everything else must be acyclic.
        counted[step["id"]] = (({main_successor(steps, step["index"])}
                                if success(step) not in routes else set())
                               if "max_hops" in step else edges)
    _acyclic(counted, path=path, fail=fail)
    seen, todo = set(), [steps[0]["id"]]
    while todo:
        node = todo.pop()
        if node is None or node in seen:
            continue
        seen.add(node)
        todo.extend(every[node])
    _orchestrate_once(steps, every, branch, path=path, fail=fail)
    for i, step in enumerate(steps):
        if step["id"] != terminal and step["id"] not in seen:
            fail(f"{path}[{i}]", f"step {step['id']!r} can never run (no route or main-line "
                 "path reaches it)")
    for node in seen:
        trail, current = set(), node
        while current is not None:
            if current in trail:
                fail(f"{path}[{ids[node]['index']}].on_result",
                     f"the flow can never finish from step {node!r}: its done results loop "
                     "back without reaching the end")
            trail.add(current)
            current = on_done[current]
    _inputs_settled(steps, nodes, on_done, path=path, fail=fail)


def _orchestrate_once(steps, every: dict[str, set], branch: set[str], *, path: str,
                      fail) -> None:
    """An orchestrate step is on the main line and no route leads back to it (#1240): it
    applies its work once and is never run again after that."""
    for i, step in enumerate(steps):
        if "orchestrate" not in step:
            continue
        if step["id"] in branch:
            fail(f"{path}[{i}]", "an orchestrate step cannot be a branch step (the target of a "
                 "failure route); it runs on the main line only")
        seen, todo = set(), list(every.get(step["id"], ()))
        while todo:
            node = todo.pop()
            if node is not None and node not in seen:
                seen.add(node)
                todo.extend(every.get(node, ()))
        if step["id"] in seen:
            fail(f"{path}[{i}]", f"a route leads back to the orchestrate step {step['id']!r}, "
                 "which never runs again once its work is applied; route to a step after it")


def _inputs_settled(steps, nodes, on_done, *, path: str, fail) -> None:
    """Every input of a routed-to or main-line step comes from a step that settled ``done``
    on every path to it, so a branch that may never run cannot be a step's only producer.

    A must-analysis over the branch graph: ``before[X]`` is the set of steps with a
    ``done`` attempt on every path from the first step to ``X``. A ``done`` edge adds
    its source; a failure route does not (that attempt produced nothing usable),
    except out of a check step: both of its results settle ``done`` with its record.
    """
    from garuda.config.garuda_yaml import input_source

    ids = [s["id"] for s in nodes]
    incoming: dict[str, list[tuple[str, bool]]] = {i: [] for i in ids}
    for step in nodes:
        if on_done[step["id"]] is not None:
            incoming[on_done[step["id"]]].append((step["id"], True))
        for result, target in (step.get("on_result") or {}).items():
            if result != success(step):
                incoming[target].append((step["id"], is_check(step)))
    first = steps[0]["id"]
    before: dict[str, set] = {i: set(ids) for i in ids}
    before[first] = set()
    changed = True
    while changed:
        changed = False
        for node in ids:
            if node == first:
                continue
            sources = [before[src] | ({src} if done else set())
                       for src, done in incoming[node]]
            new = set.intersection(*sources) if sources else set()
            if new != before[node]:
                before[node], changed = new, True
    by_id = {s["id"]: s for s in steps}
    for step in nodes:
        settled = before[step["id"]]
        for j, entry in enumerate(step.get("inputs", [])):
            kind, source, _member = input_source(entry)
            producers = [source] if source is not None else [
                s for s in settled if kind in by_id[s].get("outputs", [])]
            if source is not None and source in settled:
                continue
            if source is None and producers:
                continue
            fail(f"{path}[{step['index']}].inputs[{j}]",
                 f"no step that always finishes before {step['id']!r} outputs {kind}"
                 + (f" (from {source!r})" if source is not None else "")
                 + "; a branch step may never run, so it cannot be the only producer")


def _acyclic(edges: dict[str, set], *, path: str, fail) -> None:
    state: dict[str, int] = {}

    def visit(node, stack):
        if node is None:
            return
        if state.get(node) == 2:
            return
        if state.get(node) == 1:
            loop = stack[stack.index(node):] + [node]
            fail(path, f"undeclared loop {' -> '.join(loop)}; set max_hops on a step that "
                 "routes in it")
        state[node] = 1
        for target in sorted(e for e in edges.get(node, ()) if e is not None):
            visit(target, stack + [node])
        state[node] = 2

    for node in edges:
        visit(node, [])


def initial_state(steps) -> dict:
    return {"version": STATE_VERSION, "next": {"step": first_step(steps), "attempt": 1},
            "hops": {}, "path": []}


def load_state(record, steps) -> dict | None:
    """A recorded ``flow_branch`` checked against the current definition, else ``None``."""
    ids = {s["id"] for s in steps}
    if not isinstance(record, dict) or record.get("version") != STATE_VERSION:
        return None
    nxt, hops, trail = record.get("next"), record.get("hops"), record.get("path")
    if not (isinstance(nxt, dict) and (nxt.get("step") is None or nxt.get("step") in ids)
            and type(nxt.get("attempt")) is int and nxt["attempt"] >= 1):
        return None
    if not (isinstance(hops, dict) and all(k in ids and type(v) is int and v >= 0
                                           for k, v in hops.items())):
        return None
    if not isinstance(trail, list) or not all(isinstance(row, dict) for row in trail):
        return None
    return {"version": STATE_VERSION, "next": dict(nxt), "hops": dict(hops), "path": list(trail)}


def route_note(state: dict, step_id: str) -> str:
    """The prompt note for a step a failure route sent the flow to, else ``""``.

    Only what Garuda recorded (the step, its attempt and the stop code), never
    agent text; taken from the recorded path, so a resume gives the same note,
    also after the routed-to step's own attempt stopped the flow.
    """
    last = next((row for row in reversed(state.get("path") or [])
                 if not (isinstance(row, dict) and row.get("stop")
                         and row.get("step") == step_id)), None)
    if not (isinstance(last, dict) and last.get("to") == step_id
            and last.get("result") not in (None, DONE, CHECK_PASSED)):
        return ""
    if last.get("result") == CHECK_FAILED:
        return (f"[garuda] This step runs because the check step {last.get('step')} (attempt "
                f"{last.get('attempt')}) gave {CHECK_FAILED}: its command exited non-zero, a "
                "result Garuda measured. Its record is in your inputs as findings, when the "
                "step declares them. Inspect the workspace before acting.")
    return (f"[garuda] This step runs because step {last.get('step')} (attempt "
            f"{last.get('attempt')}) stopped with {last.get('result')}, a result Garuda recorded. "
            "Inspect the workspace and that step's inputs before acting.")


def path_line(record) -> str | None:
    """``flow show``'s one-line path, for example ``check#1 -flow.step_failed-> fix#1 -done-> check#2``.

    An attempt that stopped the flow reads ``check#2 -flow.step_failed-> stopped
    (flow.max_hops_reached);`` and the step a resume runs next follows as ``next: check#3``.
    """
    if not isinstance(record, dict) or not isinstance(record.get("path"), list):
        return None
    parts: list[str] = []
    stopped = False
    for row in record["path"]:
        if not isinstance(row, dict):
            continue
        parts.append(f"{row.get('step')}#{row.get('attempt')}")
        stopped = bool(row.get("stop"))
        if stopped:
            why = f" ({row['stop']})" if row["stop"] != row.get("result") else ""
            parts.append(f"-{row.get('result')}-> stopped{why};")
        else:
            parts.append(f"-{row.get('result')}->")
    if not parts:
        return None
    nxt = record.get("next") if isinstance(record.get("next"), dict) else {}
    cursor = f"{nxt['step']}#{nxt.get('attempt')}" if nxt.get("step") else "end"
    parts.append(f"next: {cursor}" if stopped else cursor)
    hops = record.get("hops") if isinstance(record.get("hops"), dict) else {}
    counts = ", ".join(f"{k} {v}" for k, v in sorted(hops.items()))
    return "  path: " + " ".join(parts) + (f" (hops: {counts})" if counts else "")
