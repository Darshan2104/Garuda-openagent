"""From a model's answer to a checked change of ``garuda.yaml`` (#1278).

The answer is untrusted text. Only one flow and new roles are read from it; every other key is
refused. A new role may use only a harness and model the user's configuration already names, no
more permission than the user's roles on that harness have, and never an allow-list, fallback,
consult or agent. The result is then loaded with the real loader, checked as ``garuda config
check`` does, and its roles are checked as a start of the flow would. Nothing is run or written.
"""

from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field, replace

from garuda.config import garuda_yaml as gy
from garuda.flow_authoring import skill
from garuda.flow_authoring.setup import Setup, describe, resolve

MAX_ANSWER = 64_000
REFUSAL = "CANNOT:"
_BLOCK = re.compile(r"^```(?:ya?ml)?[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)
#: What a drafted role may set. Anything that grants more than its harness and mode do
#: (``approvals``, ``fallback``, ``consult``, ``agent``) is for the user to write.
ROLE_KEYS = ("harness", "model_id", "effort", "permissions", "write_policy", "harness_mode",
             "description")
#: Settings a yes also turns on in ``garuda.yaml``, and what each means.
SETTINGS = {
    "signoff_steps": "lets a flow stop and wait for your yes (`garuda flow signoff`)",
    "parallel_edits": "lets a delegate step with mode: edit change files with several agents at once",
}


class Problems(Exception):
    """What is wrong with a draft, one message each: shown to the user and sent for a repair."""

    def __init__(self, found: list[str]):
        super().__init__("\n".join(found))
        self.found = found


class Declined(Exception):
    """The model says Garuda cannot do this; the message is its reason."""


@dataclass
class Draft:
    name: str
    flow: dict
    roles: dict = field(default_factory=dict)
    #: ``approvals`` settings a yes turns on.
    settings: tuple[str, ...] = ()
    #: ``flows`` switches the user must turn on in settings.yaml before a run.
    switches: tuple[str, ...] = ()
    notes: str = ""
    advice: list[dict] = field(default_factory=list)
    resolved: gy.Resolved | None = None
    #: The whole new garuda.yaml, and whether it had to be written out afresh.
    text: str = ""
    rewritten: bool = False

    def added(self) -> dict:
        return {**({"roles": self.roles} if self.roles else {}),
                **({"approvals": {key: True for key in self.settings}} if self.settings else {}),
                "flows": {self.name: self.flow}}


# --- the prompt ------------------------------------------------------------------------


def prompt(request: str, setup: Setup, *, name: str | None = None) -> str:
    return f"""Write one Garuda flow for the request below. Use this guide.

<guide>
{skill.body()}
</guide>

<setup>
{describe(setup)}
</setup>

<request>
{request.strip()}
</request>

How to answer:
- Give exactly one ```yaml block. It holds `flows:` with one flow and, only if you need new roles, `roles:` with just the new ones. No other top-level key.
- {f"Name the flow {name}." if name else "Give the flow a short, new name in lower-case-with-hyphens."}
- After the block, add at most three short plain sentences for the user: what you assumed, or what the flow will not do.
- If a flow cannot do the main thing the request asks for, give no YAML. Answer with one line that starts with `{REFUSAL}` and says in plain words what is not possible and what a flow could do instead.
- You have no tools and need none. Do not ask questions; the answer is final."""


def repair_prompt(first: str, answer: str, found: list[str]) -> str:
    listed = "\n".join(f"- {line}" for line in found)
    return f"""{first}

You already answered this once. Garuda checked that answer and refused it.

<your-answer>
{answer.strip()[:MAX_ANSWER]}
</your-answer>

<problems>
{listed}
</problems>

Answer again in full, as described above, with every problem fixed. Change nothing else."""


# --- reading the answer --------------------------------------------------------------------


def hidden(text: str) -> bool:
    """Whether ``text`` has characters a terminal would not show, or would act on."""
    return any(c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs")
               for c in text)


def printable(text: str) -> str:
    """``text`` safe to print: hidden and control characters are dropped."""
    return "".join(c for c in text if not hidden(c))


def read(answer: str) -> tuple[dict, str]:
    """``(document, notes)`` of an answer. Raises :class:`Declined` or :class:`Problems`."""
    from garuda.agents.frontmatter import MAX_ALIASES, alias_count, load_yaml_unique

    text = answer.replace("\r\n", "\n")
    if len(text) > MAX_ANSWER:
        raise Problems([f"the answer is longer than {MAX_ANSWER} characters"])
    blocks = _BLOCK.findall(text)
    if not blocks:
        for line in text.splitlines():
            said = line.strip().strip("*`> ")
            if said.startswith(REFUSAL) and said[len(REFUSAL):].strip(" *"):
                raise Declined(printable(said[len(REFUSAL):].strip(" *"))[:1000])
        raise Problems(["there is no ```yaml block in the answer"])
    if len(blocks) > 1:
        raise Problems([f"the answer has {len(blocks)} code blocks; give exactly one"])
    if hidden(blocks[0]):
        raise Problems(["the YAML has hidden or control characters; use plain text only"])
    import yaml

    try:
        if alias_count(blocks[0]) > MAX_ALIASES:
            raise Problems(["the YAML uses too many aliases"])
        doc = load_yaml_unique(blocks[0])
    except yaml.YAMLError as exc:
        raise Problems([f"the block is not valid YAML: {exc}"]) from exc
    if not isinstance(doc, dict):
        raise Problems(["the YAML block must hold `flows:` with one flow"])
    return doc, printable(_BLOCK.sub("", text).strip())[:1000]


# --- checking it -----------------------------------------------------------------------------


def _new_roles(found: dict, setup: Setup) -> dict:
    """The answer's roles the user does not have. Raises :class:`Problems`."""
    problems, new = [], {}
    config = setup.resolved.config
    known: dict[str, set] = {}
    ceiling: dict[str, int] = {}
    for role in setup.roles.values():
        for entry in (role, *role.get("fallback", ())):
            known.setdefault(entry["harness"], set()).add(entry.get("model_id"))
        rank = gy.PERMISSIONS.index(role.get("permissions", "smart"))
        ceiling[role["harness"]] = max(rank, ceiling.get(role["harness"], 0))
    for name, spec in config.get("harnesses", {}).items():
        known.setdefault(name, set()).update(spec.get("allowed_models", ()))
    for name, spec in found.items():
        at = f"roles.{name}"
        if name in setup.roles:
            mine = setup.roles[name]
            if any(mine.get(key) != value for key, value in spec.items()):
                problems.append(f"{at}: the user already has this role and it is not changed; "
                                "leave it out, or give yours a new name")
            continue
        extra = sorted(set(spec) - set(ROLE_KEYS))
        if extra:
            problems.append(f"{at}: a new role may not set {', '.join(extra)}")
        harness, model = spec["harness"], spec.get("model_id")
        if harness not in known:
            problems.append(f"{at}.harness: {harness} is not set up here; use one of "
                            f"{', '.join(sorted(known))}")
            continue
        models = sorted(m for m in known[harness] if m)
        if model is not None and model not in known[harness]:
            problems.append(f"{at}.model_id: {model} is not a model the user has configured for "
                            f"{harness}; " + (f"use one of {', '.join(models)}" if models else
                                              "leave model_id out"))
        limit = ceiling.get(harness, gy.PERMISSIONS.index("smart"))
        if gy.PERMISSIONS.index(spec.get("permissions", "smart")) > limit:
            problems.append(f"{at}.permissions: more than the user's own roles on {harness} have; "
                            f"use {gy.PERMISSIONS[limit]} or stricter")
        new[name] = spec
    if problems:
        raise Problems(problems)
    return new


def _switches(steps: list[dict]) -> tuple[str, ...]:
    from garuda.flows import branching

    needed = []
    if branching.uses_branching(steps) and not branching.enabled():
        needed.append("branching")
    if any(branching.is_check(step) for step in steps) and not branching.check_steps_enabled():
        needed.append("check_steps")
    return tuple(needed)


def _role_problems(draft: Draft, setup: Setup) -> list[str]:
    """What ``garuda config check`` and a start of the flow would refuse about its roles."""
    import uuid

    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.core.sessions import SessionStore
    from garuda.flows import packaged
    from garuda.flows.engine import FlowRunner, FlowStopped
    from garuda.interfaces.config_check import ERROR, _role_rows
    from garuda.runtime.registry import RegistryError

    used = packaged.required_roles(draft.flow)
    mine = replace(draft.resolved, config={
        **draft.resolved.config,
        "roles": {k: v for k, v in draft.resolved.config["roles"].items() if k in used}})
    rows, external = _role_rows(mine, prepare_runtime_catalog(setup.workspace), probe=False,
                                probe_plan=None)
    found = [f"roles.{row['role']}: {row['detail']}" for row in rows if row["status"] == ERROR]
    if found:
        return found
    # The runner refuses a flow whose switch is off before it looks at any role, so the role
    # checks see the steps without their routes and commands.
    steps = [{k: v for k, v in step.items() if k not in ("on_result", "max_hops")}
             for step in gy.effective_flow_steps(draft.flow) if "check" not in step]
    if steps:
        try:
            FlowRunner(SessionStore(), setup.workspace, draft.name, {**draft.flow, "steps": steps},
                       draft.resolved, task="", launcher=None,
                       flow_session=str(uuid.uuid4())).check_roles()
        except FlowStopped as exc:
            return [f"step {exc.step}: {exc}"]
        except (gy.GarudaConfigError, RegistryError) as exc:
            return [str(exc)]
    from garuda.config import flow_advice
    from garuda.interfaces.config_check import flow_advice_rows

    only = replace(draft.resolved, config={**draft.resolved.config,
                                           "flows": {draft.name: draft.flow}})
    draft.advice = flow_advice_rows(only, external, protections_on=flow_advice.protections_on())
    return []


def check(answer: str, setup: Setup, current: str, *, name: str | None = None) -> Draft:
    """The :class:`Draft` an answer makes of ``current`` (the user file's text).

    Raises :class:`Declined`, or :class:`Problems` with everything found at that stage.
    """
    doc, notes = read(answer)
    extra = sorted(str(key) for key in doc if key not in ("version", "flows", "roles"))
    if extra:
        raise Problems([f"leave out {', '.join(extra)}: only flows and roles are taken from the "
                        "answer"])
    flows = doc.get("flows")
    if not isinstance(flows, dict) or len(flows) != 1:
        raise Problems(["`flows:` must hold exactly one flow"])
    if name is not None:
        flows = {name: next(iter(flows.values()))}
    try:
        parsed = gy.parse({"version": gy.VERSION, "flows": flows,
                           **({"roles": doc["roles"]} if doc.get("roles") else {})})
    except gy.GarudaConfigError as exc:
        raise Problems([str(exc)]) from exc
    (flow_name, flow), = parsed["flows"].items()
    flow = {key: flow[key] for key in ("description", *flow) if key in flow}
    if flow_name in setup.taken:
        raise Problems([f"flows.{flow_name}: there is already a flow with this name; choose "
                        "another name"])
    from garuda.flows import packaged

    roles = _new_roles(parsed.get("roles", {}), setup)
    used = packaged.required_roles(flow)
    unknown = [r for r in used if r not in roles and r not in setup.roles]
    if unknown:
        raise Problems([f"role {r} does not exist; use one of {', '.join(setup.roles)}, or define "
                        "it under roles:" for r in unknown])
    draft = Draft(flow_name, flow, {k: v for k, v in roles.items() if k in used}, notes=notes)
    needs = {"signoff_steps": any("signoff" in s for s in flow["steps"]),
             "parallel_edits": any(gy.is_edit_delegate(s) for s in flow["steps"])}
    mine = setup.resolved.config.get("approvals", {})
    draft.settings = tuple(key for key, need in needs.items() if need and mine.get(key) is not True)
    refused = [key for key in draft.settings if mine.get(key) is False]
    if refused:
        raise Problems([f"the user turned approvals.{key} off, so the flow may not need it"
                        for key in refused])
    draft.switches = _switches(gy.effective_flow_steps(flow))
    try:
        draft.text, draft.rewritten = merge(current, draft.added())
        draft.resolved = resolve(gy.load_text(draft.text))
    except gy.GarudaConfigError as exc:
        raise Problems([str(exc)]) from exc
    found = _role_problems(draft, setup)
    if found:
        raise Problems(found)
    return draft


# --- the new file ------------------------------------------------------------------------------


def render(doc: dict) -> str:
    """YAML a person can read: short lists on one line, long text as a block."""
    import yaml

    class Dumper(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    def text(dumper, value):
        return dumper.represent_scalar("tag:yaml.org,2002:str", value,
                                       style="|" if "\n" in value else None)

    def listed(dumper, value):
        return dumper.represent_sequence("tag:yaml.org,2002:seq", value, flow_style=all(
            not isinstance(v, (dict, list)) for v in value))

    Dumper.add_representer(str, text)
    Dumper.add_representer(list, listed)
    return yaml.dump(doc, Dumper=Dumper, sort_keys=False, default_flow_style=False,
                     allow_unicode=True, width=96)


def _insert(text: str, section: str, entry: dict) -> str | None:
    """``text`` with ``entry`` at the end of its ``section`` mapping, comments kept; ``None``
    when the file is laid out in a way this cannot add to."""
    import yaml

    if not text.endswith("\n"):
        text += "\n"
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    node = next((value for key, value in root.value if key.value == section), None)
    if node is None:
        return f"{text}\n{render({section: entry})}"
    if not isinstance(node, yaml.MappingNode) or node.flow_style or not node.value:
        return None
    pad = " " * node.value[0][0].start_mark.column
    block = "".join(pad + line if line.strip() else line
                    for line in render(entry).splitlines(keepends=True))
    lines = text.splitlines(keepends=True)
    at = min(node.end_mark.line, len(lines))
    while at and (not lines[at - 1].strip() or lines[at - 1].lstrip().startswith("#")):
        at -= 1  # the mapping ends at its last value, not at what follows it
    return "".join([*lines[:at], block, *lines[at:]])


def merge(text: str, added: dict) -> tuple[str, bool]:
    """``(new text, rewritten)``: ``text`` with ``added`` in it.

    Garuda adds lines and leaves the rest of the file as it is. The result must load to
    exactly the old content plus ``added``; when it does not, the whole file is written out
    afresh instead (``rewritten``: its comments are lost).
    """
    import yaml

    from garuda.agents.frontmatter import load_yaml_unique

    wanted = copy.deepcopy(load_yaml_unique(text))
    for section, entry in added.items():
        for key, value in entry.items():
            wanted.setdefault(section, {})[key] = value
    new: str | None = text
    try:
        for section, entry in added.items():
            new = _insert(new, section, entry)
            if new is None:
                break
        if new is not None and load_yaml_unique(new) == wanted:
            return new, False
    except yaml.YAMLError:
        pass
    return render(wanted), True
