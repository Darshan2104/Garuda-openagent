"""Every packaged flow has a section with a Mermaid diagram that matches its definition.

``docs/workflows/starters.md`` draws each flow in ``garuda/flows/packaged.py``.
These tests read the definitions, not the descriptions, so a packaged flow added
without a section, or a step, role, round limit or worker count changed without
its diagram, fails here. ``docs/overview/key-features.md`` lists the not-yet-supported
gaps with their issue links.
"""

import pathlib
import re

import pytest

from garuda.config import garuda_yaml as gy
from garuda.flows import packaged

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
STARTERS = REPO_ROOT / "docs" / "workflows" / "starters.md"
OFFERS = REPO_ROOT / "docs" / "overview" / "key-features.md"
ISSUES = "https://github.com/Darshan2104/Garuda-openagent/issues/"
NODE_SHAPES = r'(?:\[\[|\[|\{\{|\(\[)"([^"]*)"'


def _sections() -> dict[str, str]:
    """``{flow name: section text}`` for each ``### `name` `` heading of the page."""
    text = STARTERS.read_text()
    parts = re.split(r"^### `([a-z0-9-]+)`\n", text, flags=re.MULTILINE)
    return {name: re.split(r"^##+ ", body, maxsplit=1, flags=re.MULTILINE)[0]
            for name, body in zip(parts[1::2], parts[2::2], strict=True)}


def _diagram(name: str) -> str:
    section = _sections().get(name)
    assert section is not None, f"docs/workflows/starters.md has no section for {name}"
    blocks = re.findall(r"^```mermaid\n(.*?)^```$", section, flags=re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1, f"the {name} section needs exactly one mermaid block"
    return blocks[0]


def _label(block: str, node: str) -> str | None:
    match = re.search(rf"(?<![\w-]){re.escape(node)}{NODE_SHAPES}", block)
    return match.group(1) if match else None


def test_every_packaged_flow_has_a_section_and_nothing_else():
    assert sorted(_sections()) == sorted(packaged.FLOWS)


@pytest.mark.parametrize("name", sorted(packaged.FLOWS))
def test_diagram_matches_the_packaged_definition(name):
    flow = packaged.FLOWS[name]
    block = _diagram(name)
    assert block.startswith("flowchart "), name
    for step in flow["steps"]:
        sid = step["id"]
        if "parallel" in step or "delegate" in step or "orchestrate" in step:
            assert re.search(rf'^\s*subgraph {re.escape(sid)} \["{re.escape(sid)} · ',
                             block, flags=re.MULTILINE), (name, sid)
        elif "signoff" in step:
            label = _label(block, sid)
            assert label is not None and "sign off" in label, (name, sid)
            assert re.search(rf'(?<![\w-]){sid}\{{\{{', block), (name, sid, "a hexagon")
            assert f"timeout_min: {step['signoff']['timeout_min']}" in label, (name, sid)
            assert f"max_rounds: {step['signoff']['max_rounds']} notes" in block, (name, sid)
        else:
            label = _label(block, sid)
            assert label is not None, (name, sid, "no node for the step")
            assert label.startswith(f"{sid} · {step['role']}"), (name, sid, label)
            read_only = step.get("write_policy") == "no-edits"
            assert ("read-only" in label) == read_only, (name, sid, label)
        for role in gy.step_roles(step):
            assert role in block, (name, sid, role)
        for artifact in step.get("outputs", []):
            assert artifact in block, (name, sid, artifact)
        if "parallel" in step:
            assert "one snapshot, read-only" in block, (name, sid)
        if "delegate" in step:
            spec = step["delegate"]
            assert f"max_workers: {spec['max_workers']}" in block, (name, sid)
            if spec.get("mode") == "edit":
                assert "mode: edit" in block and "Garuda combines" in block, (name, sid)
            else:
                assert f"max_rounds: {spec['max_rounds']} worker rounds" in block, (name, sid)
        if "orchestrate" in step:
            spec = step["orchestrate"]
            for name_ in spec["agents"]:
                assert name_ in block, (name, sid, name_)
            assert f"max_rounds: {spec['max_rounds']}" in block, (name, sid)
            assert f"max_parallel: {spec['max_parallel']} tasks at once" in block, (name, sid)
            assert "Garuda applies" in block, (name, sid)
        if "review" in step:
            rounds = step["review"]["max_rounds"]
            assert f"max_rounds: {rounds}" in block, (name, sid)
            if rounds:
                assert f"up to {rounds + 1} rounds" in block, (name, sid)
                loop = rf"-->\|\"changes requested[^\n]*\| {re.escape(sid)}\s*$"
                assert re.search(loop, block, flags=re.MULTILINE), (name, sid, "no loop back")
            else:
                assert "flow.review_changes_requested" in block, (name, sid)


@pytest.mark.parametrize("name", sorted(packaged.FLOWS))
def test_section_names_roles_setting_and_run_command(name):
    flow = packaged.FLOWS[name]
    section = _sections()[name]
    roles_line = next(line for line in section.splitlines() if line.startswith("- **Roles:**"))
    assert [f"`{role}`" in roles_line for role in packaged.required_roles(flow)] \
        == [True] * len(packaged.required_roles(flow)), (name, roles_line)
    settings = packaged.needed_settings(flow, None)
    setting_line = next(line for line in section.splitlines()
                        if line.startswith("- **Opt-in setting:**"))
    if settings:
        assert all(f"`{s}: true`" in setting_line for s in settings), (name, setting_line)
    else:
        assert setting_line == "- **Opt-in setting:** none", name
    edits = any(step.get("write_policy") != "no-edits" and "parallel" not in step
                and "signoff" not in step
                and ("delegate" not in step or gy.is_edit_delegate(step))
                for step in flow["steps"])
    assert f"- **Edits code:** {'yes' if edits else 'no'}" in section, name
    assert f"garuda flow run {name} " in section, name


def test_pick_table_lists_every_packaged_flow():
    text = STARTERS.read_text()
    table = text[text.index("### Which flow should I pick?"):text.index("### How to read")]
    for name in packaged.FLOWS:
        assert f"[`{name}`](#{name})" in table, name


def test_offer_page_links_every_open_gap_issue():
    text = OFFERS.read_text()
    gaps = text[text.index("## Not supported yet"):]
    for number in ():  # #1172, #1173, #1174 and #1183 are done
        assert f"({ISSUES}{number})" in gaps, number
    assert f"({ISSUES}1183)" not in gaps  # confined copies closed it
    assert f"({ISSUES}1173)" not in gaps  # garuda init --flows closed it
    assert f"({ISSUES}1172)" not in gaps  # owned delegate steps closed it
    assert "What Garuda offers: overview/key-features.md" in (REPO_ROOT / "mkdocs.yml").read_text()
