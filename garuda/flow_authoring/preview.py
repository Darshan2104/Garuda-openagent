"""A draft in plain words, for the person who decides (#1278).

What each step may do comes from Garuda's role rules (:func:`garuda.flow_authoring.setup.powers`),
never from what the model wrote about it.
"""

from __future__ import annotations

from dataclasses import replace

from garuda.config import garuda_yaml as gy
from garuda.flow_authoring.draft import SETTINGS, Draft, printable, render
from garuda.flow_authoring.setup import EVERYTHING, Powers, Setup, powers


def _agent(draft: Draft, setup: Setup, role: str, *, no_edits: bool = False) -> tuple[str, Powers]:
    """``role`` with its harness and model, and what it may do."""
    from garuda.runtime.roles import plan_role

    spec = draft.resolved.config["roles"][role]
    label = f"{role} ({' · '.join(v for v in (spec['harness'], spec.get('model_id')) if v)})"
    try:
        plan = plan_role(replace(draft.resolved, role=role), setup.catalog)
    except Exception:  # noqa: BLE001 - never less than everything for a role nobody can judge
        return label, EVERYTHING
    return label, powers(plan, no_edits=no_edits)


def _join(all_powers: list[Powers]) -> Powers:
    return Powers(*("; ".join(dict.fromkeys(p for p in values if p)) or None
                    for values in zip(*((p.edit, p.run, p.web) for p in all_powers), strict=True)))


def step_facts(draft: Draft, setup: Setup, step: dict) -> tuple[str, Powers]:
    """``(what the step is, what it may do)``."""
    if "signoff" in step:
        return f"waits until you approve the {step['signoff']['artifact']}", Powers()
    if "check" in step:
        run = step["check"]["run"]
        command = run if isinstance(run, str) else " ".join(run)
        where = f" (in {step['check']['cwd']})" if step["check"].get("cwd") else ""
        return "Garuda runs a command, no agent", Powers(
            "the command can change files", f"runs on your computer: {command}{where}",
            "the command can use the network")
    if "parallel" in step:
        agents = [_agent(draft, setup, role, no_edits=True) for role in step["parallel"]]
        return "at the same time: " + ", ".join(a for a, _ in agents), _join([p for _, p in agents])
    if "delegate" in step:
        spec = step["delegate"]
        lead, lead_can = _agent(draft, setup, spec["lead"])
        worker, worker_can = _agent(draft, setup, spec["worker"])
        what = f"{lead} splits the work between up to {spec['max_workers']} x {worker}"
        if gy.is_edit_delegate(step):
            can = _join([lead_can, worker_can])
            return what, replace(can, edit=can.edit or "the workers' changes are applied")
        if spec.get("citer"):
            what += f", then {_agent(draft, setup, spec['citer'])[0]} adds the sources"
        return what, Powers(web="its workers search the web and open public pages")
    if "orchestrate" in step:
        spec = step["orchestrate"]
        agents = [_agent(draft, setup, a["role"]) for a in spec["agents"].values()]
        lead, lead_can = _agent(draft, setup, spec["lead"])
        can = _join([lead_can, *(p for _, p in agents)])
        if any(a["web"] for a in spec["agents"].values()):
            can = replace(can, web="can use the web")
        return (f"{lead} decides which agent does what: "
                + ", ".join(f"{n} on {a['role']}" for n, a in spec["agents"].items())), can
    no_edits = step.get("write_policy") == "no-edits"
    return _agent(draft, setup, step["role"], no_edits=no_edits)


def _flow_of(step: dict) -> list[str]:
    lines = []
    reads = ", ".join(f"{kind} from {source}" + (f":{member}" if member else "") if source else kind
                      for kind, source, member in map(gy.input_source, step.get("inputs", [])))
    gives = ", ".join(step.get("outputs", []))
    if reads or gives:
        lines.append("; ".join(p for p in (f"reads {reads}" if reads else "",
                                           f"gives {gives}" if gives else "") if p))
    if step.get("review"):
        rounds = step["review"].get("max_rounds", 1)
        lines.append(f"{step['review']['by']} reviews it"
                     + (f" and can send it back {rounds} time{'s' * (rounds != 1)}" if rounds else ""))
    said = {"check.failed": "if the command fails", "check.passed": "if the command passes",
            "done": "when done"}
    for result, target in step.get("on_result", {}).items():
        lines.append(f"{said.get(result, f'on {result}')}, go to {target}")
    if step.get("max_hops"):
        lines.append(f"at most {step['max_hops']} time{'s' * (step['max_hops'] != 1)}, "
                     "then the flow stops")
    return lines


def lines(draft: Draft, setup: Setup, target) -> list[str]:
    steps = gy.effective_flow_steps(draft.flow)
    out = [f"Flow: {draft.name}"]
    if draft.flow.get("description"):
        out.append(f"  {draft.flow['description']}")
    if draft.flow.get("isolation") == "worktree":
        out.append("  It works in its own Git worktree, not in your checkout.")
    out += ["", "Steps:"]
    warnings, calm = [], []
    for number, step in enumerate(steps, 1):
        what, can = step_facts(draft, setup, step)
        out.append(f"  {number}. {step['id']}: {what}")
        out += [f"       {line}" for line in _flow_of(step)]
        found = [text for text in (can.edit, can.run, can.web) if text]
        warnings += [f"  ! {step['id']}: {text}" for text in found]
        if not found:
            calm.append(step["id"])
    out += ["", "What it can touch:"]
    out += warnings
    if calm:
        out.append(f"  {', '.join(calm)}: cannot edit files, run commands or use the web")
    out.append("  (By Garuda's rules for your roles. A harness's own settings can allow more.)")
    if draft.roles:
        out += ["", "New roles (on harnesses and models you already use):"]
        for name, spec in draft.roles.items():
            out.append(f"  {name}: " + ", ".join(f"{k} {v}" for k, v in spec.items()))
    if draft.settings:
        out += ["", "Your yes also turns on, in the same file:"]
        out += [f"  approvals.{key}: {SETTINGS[key]}" for key in draft.settings]
    if draft.switches:
        out += ["", "Before its first run you must turn on, in settings.yaml: "
                + ", ".join(f"flows.{key}" for key in draft.switches)]
    tips: dict[str, list[dict]] = {}
    for item in draft.advice:
        tips.setdefault(item["code"], []).append(item)
    if tips:
        out += ["", "Tips (it runs without them):"]
        for items in tips.values():
            where = ", ".join(dict.fromkeys(i["step"] for i in items if i.get("step")))
            out.append(f"  {where or draft.name}: {items[0]['fix']}")
    if draft.notes:
        out += ["", "The model's own notes (Garuda did not check them):"]
        out += [f"  | {line}" for line in draft.notes.splitlines() if line.strip()]
    out += ["", f"This is added to {target}:", ""]
    out += [f"  {line}" for line in render(draft.added()).rstrip().splitlines()]
    if draft.rewritten:
        out += ["", "Note: Garuda cannot add to your file without writing it out again, so its "
                "comments will be lost. The old file is kept as a backup."]
    return [printable(line) for line in out]


def switch_lines(draft: Draft) -> list[str]:
    """What to turn on in settings.yaml first, which Garuda never writes."""
    from garuda.config.agent_home import global_settings_path

    if not draft.switches:
        return []
    return [f"This flow runs a command or takes different routes, which is off until you turn it "
            f"on. Add this to {global_settings_path()} (under `flows:` if you have that already):",
            "  flows:", *(f"    {key}: true" for key in draft.switches)]
