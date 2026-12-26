"""``garuda flow new`` and ``garuda flow skill`` (#1278). The work is in :mod:`garuda.flow_authoring`."""

from __future__ import annotations

import sys
from pathlib import Path

#: Roles tried in this order when neither ``--role`` nor ``defaults.role`` names one.
PREFERRED = ("planner", "lead", "coder")


def add_parsers(flow_sub) -> None:
    new = flow_sub.add_parser(
        "new", help="Describe a workflow in plain words; one of your roles drafts it, Garuda "
                    "checks it and adds it to your garuda.yaml after your yes")
    new.add_argument("description", nargs="?", default=None,
                     help="What the flow should do; asked for when left out")
    new.add_argument("-f", "--file", help="Read the description from a file")
    new.add_argument("--role", help="Your role that writes the draft (default: your default role)")
    new.add_argument("--name", help="The new flow's name (default: the draft names it)")
    new.add_argument("--workspace", default=".")
    skill = flow_sub.add_parser(
        "skill", help="Print the skill that teaches an agent to write flows, or install it")
    skill.add_argument("--install", choices=("garuda", "claude", "codex"),
                       help="Install it for this agent; a copy that differs is never overwritten")


def run(args, *, confirmed, interactive) -> int:
    if args.flow_command == "skill":
        return _skill(args)
    try:
        return _new(args, confirmed=confirmed, interactive=interactive)
    except KeyboardInterrupt:
        print("\n[garuda] stopped; nothing was written", file=sys.stderr)
        return 130


def _error(message: str, code: int = 2) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return code


def _skill(args) -> int:
    from garuda.flow_authoring import skill

    if not args.install:
        print(skill.text(), end="")
        return 0
    try:
        path, written = skill.install(skill.install_dir(args.install))
    except (skill.SkillRefused, OSError) as exc:
        return _error(f"flow.skill_not_installed: {exc}")
    print(f"[garuda] {'installed' if written else 'already installed:'} {path}")
    return 0


def _description(args, interactive) -> str | None:
    if args.file:
        return Path(args.file).read_text(encoding="utf-8")
    if args.description is None and interactive():
        print("What should the flow do? Say who does what, and what must not happen.\n> ",
              end="", file=sys.stderr, flush=True)
        try:
            return input()
        except EOFError:
            return None
    return args.description


def _author(setup, wanted: str | None):
    """``(role name, plan)`` of the role to ask; raises ``ValueError`` with the reason."""
    from garuda.agents import role_agent
    from garuda.flow_authoring.ask import unsupported

    if wanted is not None and wanted not in setup.roles:
        raise ValueError(f"you have no role {wanted!r} (you have: {', '.join(setup.roles)})")
    default = setup.resolved.config.get("defaults", {}).get("role")
    names = [wanted] if wanted else list(dict.fromkeys(
        n for n in (default, *PREFERRED, *setup.roles) if n in setup.roles))
    why = []
    for name in names:
        try:
            plan = setup.plan(name)
            reason = unsupported(plan)
            if reason is None:
                return name, role_agent.bind(plan, setup.workspace)
        except Exception as exc:  # noqa: BLE001 - a role that cannot run: say why, try the next
            reason = " ".join(str(exc).split())
        why.append(f"{name}: {reason}")
    raise ValueError("no role can write the draft. " + "; ".join(why))


def _new(args, *, confirmed, interactive) -> int:
    from garuda.config import garuda_yaml as gy
    from garuda.config_sources import read_source_text
    from garuda.flow_authoring import preview, setup
    from garuda.interfaces.onboarding import write_file
    from garuda.model.config import ConfigError
    from garuda.runtime.registry import RegistryError

    target = gy.user_path()
    try:
        description = _description(args, interactive)
    except (OSError, UnicodeDecodeError) as exc:
        return _error(f"flow.description_unreadable: {exc}")
    if not description or not description.strip():
        return _error('flow.description_missing: say what the flow should do, for example: garuda '
                      'flow new "Plan the change, build it, then have another agent review it"')
    try:
        mine = setup.load(args.workspace)
        before = read_source_text(target) if mine else ""
        if args.name is not None:
            gy._name(args.name, "--name")
    except (ConfigError, RegistryError, OSError, ValueError) as exc:
        return _error(str(exc))
    if mine is None:
        return _error(f"flow.no_roles: {target} has no roles yet, and a flow is made of roles. Run "
                      "`garuda init` first: it looks at what is installed and proposes them")
    if args.name in mine.taken:
        return _error(f"flow.name_taken: there is already a flow named {args.name}. It is not "
                      "changed; pick another --name (`garuda flow list` shows them)")
    try:
        role, plan = _author(mine, args.role)
    except ValueError as exc:
        return _error(f"flow.author_unavailable: {exc}")
    draft = _drafted(description, mine, before, role, plan, args.name)
    if isinstance(draft, int):
        return draft
    print("\n".join(preview.lines(draft, mine, target)))
    switches = preview.switch_lines(draft)
    print()
    if not interactive():
        return _error("flow.new_requires_confirmation: not written; adding a flow needs your yes in "
                      "a terminal. Run this again in one, or copy the YAML above yourself")
    if not confirmed(f"Add this flow to {target}?", yes=False):
        print("[garuda] nothing was written")
        return 0
    try:
        if read_source_text(target) != before:
            return _error(f"flow.config_changed: {target} changed while you were reading, so nothing "
                          "was written. Run the command again")
        # Through a link to the file it names, so a linked garuda.yaml stays a link.
        backup = write_file(target.resolve(), draft.text)
    except (OSError, UnicodeDecodeError) as exc:
        return _error(f"flow.config_not_written: {exc}")
    print(f"[garuda] added {draft.name} to {target} (the old file is {backup})")
    if switches:
        print("\n".join(switches))
    print("[garuda] `garuda config check` has tips for it, for example time limits")
    print(f'[garuda] nothing was started. Run it with: garuda flow run {draft.name} -t "YOUR TASK"')
    return 0


def _drafted(description: str, mine, before: str, role: str, plan, name: str | None):
    """The checked draft, or an exit code after saying why there is none."""
    import asyncio

    from garuda.flow_authoring import draft
    from garuda.flow_authoring.ask import AskRefused, ask

    model = " · ".join(v for v in (plan.runtime_id, plan.model_id) if v)
    print(f"[garuda] asking your role {role} ({model}) to draft it, read-only; this can take a few "
          "minutes", file=sys.stderr, flush=True)
    first = question = draft.prompt(description, mine, name=name)
    for attempt in (1, 2):
        try:
            answer = asyncio.run(ask(plan, question))
        except AskRefused as exc:
            return _error(f"flow.draft_failed: your role {role} gave no draft: "
                          f"{draft.printable(str(exc))}. Nothing was "
                          "written. `garuda doctor` checks your harnesses; --role picks another role")
        try:
            return draft.check(answer, mine, before, name=name)
        except draft.Declined as exc:
            print(f"This cannot be done with a Garuda flow, says your role {role}:\n  {exc}\n"
                  "[garuda] nothing was written")
            return 1
        except draft.Problems as exc:
            if attempt == 1:
                print("[garuda] the draft had a mistake; asking once for a corrected one",
                      file=sys.stderr, flush=True)
                question = draft.repair_prompt(first, answer, exc.found)
                continue
            print("The draft still has problems, so it cannot be used:", file=sys.stderr)
            for line in exc.found:
                print(f"  - {draft.printable(line)}", file=sys.stderr)
            return _error("flow.draft_invalid: nothing was written. Try again with more detail about "
                          "who does what, or let a stronger role write it (--role)")
