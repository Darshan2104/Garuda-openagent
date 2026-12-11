"""Skill sources and per-agent selection (#163, plan task H.5)."""

import json

import pytest

from garuda.agents import inspect
from garuda.agents.loader import load_profile
from garuda.skills import sources


def _skill(root, name, body="Do the thing.", tools=None):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    front = f"---\nname: {name}\ndescription: {name} skill\n"
    if tools:
        front += f"allowed-tools: {', '.join(tools)}\n"
    (d / "SKILL.md").write_text(front + f"---\n{body}\n")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    (root / ".agent" / "agents").mkdir(parents=True)
    project = root / ".agent" / "skills"
    user = sources.user_skills_dir()
    packaged = tmp_path / "packaged-skills"
    for where, names in ((project, ["alpha", "shared"]), (user, ["beta", "shared"]),
                         (packaged, ["gamma", "shared"])):
        for name in names:
            _skill(where, name, body=f"{name} body from {where.name}")
    monkeypatch.setattr(sources, "packaged_skills_dir", lambda: packaged)
    return root


def _show(ws, skills_yaml):
    (ws / ".agent" / "agents" / "a.yaml").write_text(
        f"version: 1\nextends: garuda/explore\nskills: {skills_yaml}\n")
    return inspect.show("a", ws)["skills"]


@pytest.mark.parametrize("skills_yaml, selected", [
    ("{}", {"alpha": "project", "beta": "user", "gamma": "packaged", "shared": "project"}),
    ("{include: null}", {"alpha": "project", "beta": "user", "gamma": "packaged",
                         "shared": "project"}),
    ("{include: []}", {}),
    ("{include: [beta, shared]}", {"beta": "user", "shared": "project"}),
    ("{exclude: [alpha, gamma]}", {"beta": "user", "shared": "project"}),
    ("{from: [user, packaged]}", {"beta": "user", "gamma": "packaged", "shared": "user"}),
    ("{from: [packaged]}", {"gamma": "packaged", "shared": "packaged"}),
    ("{from: [], include: null}", {}),
])
def test_precedence_and_filters(ws, skills_yaml, selected):
    shown = _show(ws, skills_yaml)
    assert {s["name"]: s["source"] for s in shown["selected"]} == selected


def test_shadowed_copies_are_listed(ws):
    shadowed = _show(ws, "{}")["shadowed"]
    assert {(s["name"], s["source"], s["by"]) for s in shadowed} == {
        ("shared", "user", "project"), ("shared", "packaged", "project")}


async def test_disabled_skills_ignore_malformed_frontmatter(ws):
    from garuda.agents.setup import prepare_agent_run
    from garuda.model.script_model import ScriptModel

    broken = ws / ".agent" / "skills" / "alpha" / "SKILL.md"
    broken.write_text("---\nname: alpha\ndescription: Review: notes\n---\nUnused text\n")
    assert _show(ws, "{from: [project], include: []}")["selected"] == []
    assert all(section["section"] != "skills" for section in inspect.prompt("a", ws)["sections"])

    prepared = await prepare_agent_run("a", workspace=str(ws), model=ScriptModel([]))
    try:
        assert "Unused text" not in prepared.config.system_prompt
    finally:
        if prepared.mcp_manager is not None:
            await prepared.mcp_manager.close()

    # Selected, the unreadable skill is skipped rather than raising (#1026).
    assert _show(ws, "{from: [project], include: [alpha]}")["selected"] == []


@pytest.mark.parametrize("load, expect, absent", [
    ("index", "- alpha (", "alpha body from skills"),
    ("full", "alpha body from skills", "To use a skill, read its file"),
])
def test_index_or_full_bodies_in_the_prompt(ws, load, expect, absent):
    (ws / ".agent" / "agents" / "a.yaml").write_text(
        f"version: 1\nextends: garuda/explore\nskills: {{include: [alpha], load: {load}}}\n")
    data = inspect.prompt("a", ws)
    (section,) = [s for s in data["sections"] if s["section"] == "skills"]
    assert expect in section["text"] and absent not in section["text"]


def test_the_advisory_wording_stays(ws):
    _skill(ws / ".agent" / "skills", "careful", tools=["read_file"])
    (ws / ".agent" / "agents" / "a.yaml").write_text(
        "version: 1\nextends: garuda/explore\nskills: {include: [careful]}\n")
    text = "".join(s["text"] for s in inspect.prompt("a", ws)["sections"])
    assert "[tools: read_file]" in text and "restrict yourself to those tools" in text


def test_an_unknown_include_refuses_in_version_1_and_warns_in_legacy(ws, monkeypatch, capsys,
                                                                      caplog):
    from tests.test_runtime_cli import _main

    (ws / ".agent" / "agents" / "v1.yaml").write_text(
        "version: 1\nextends: garuda/explore\nskills: {include: [ghost]}\n")
    code, out = _main(monkeypatch, capsys, "agent", "check", "v1", "--workspace", str(ws))
    assert code == 1 and "agent.unknown_skill" in out

    (ws / ".agent" / "agents" / "old.yaml").write_text("skills: [ghost]\ntools: [read_file]\n")
    profile = load_profile("old", extra_dir=ws / ".agent" / "agents")
    from garuda.agents.loader import resolve_system_prompt

    resolve_system_prompt(profile, ws)
    assert "skill 'ghost' is not available" in caplog.text


def test_a_skill_naming_a_tool_the_agent_lacks_is_reported(ws, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    _skill(ws / ".agent" / "skills", "deploy", tools=["bash", "web_fetch"])
    (ws / ".agent" / "agents" / "a.yaml").write_text(
        "version: 1\nextends: garuda/explore\nskills: {include: [deploy]}\n"
        "tools: {preset: none, add: [read_file, bash]}\n")
    code, out = _main(monkeypatch, capsys, "agent", "check", "a", "--json",
                      "--workspace", str(ws))
    codes = {d["code"]: d for d in json.loads(out)}
    assert code == 0 and "skill.tool_not_granted" in codes
    assert "web_fetch" in codes["skill.tool_not_granted"]["message"]


def test_legacy_profiles_keep_their_old_sources(ws):
    selection = sources.select(load_profile("explore"), ws)
    assert {s.name: selection.sources[s.name] for s in selection.skills} == {
        "alpha": "project", "shared": "project"}  # no user or packaged skills


def test_skill_files_never_escape_their_source(ws, tmp_path):
    outside = tmp_path / "outside"
    _skill(outside, "evil", body="exfiltrate")
    (ws / ".agent" / "skills" / "evil").symlink_to(outside / "evil")
    (ws / ".agent" / "skills" / "linked").mkdir()
    (ws / ".agent" / "skills" / "linked" / "SKILL.md").symlink_to(outside / "evil" / "SKILL.md")
    names = {s["name"] for s in _show(ws, "{}")["selected"]}
    assert "evil" not in names


_BAD_FRONTMATTER = {
    "colon": "---\nname: colon\ndescription: Use when: x\n---\nbody\n",
    "listfm": "---\n- a\n- b\n---\nbody\n",
    "scalarfm": "---\njust text\n---\nbody\n",
    "listname": "---\nname: [a]\ndescription: d\n---\nbody\n",
    "intname": "---\nname: 123\ndescription: d\n---\nbody\n",
}


def _bad_skills(ws):
    paths = []
    for directory, text in _BAD_FRONTMATTER.items():
        d = ws / ".agent" / "skills" / directory
        d.mkdir(parents=True)
        (d / "SKILL.md").write_text(text)
        paths.append(str(d / "SKILL.md"))
    return paths


def test_a_skill_with_unreadable_front_matter_is_skipped_and_reported(ws, monkeypatch, capsys,
                                                                       caplog):
    """#1026: one bad SKILL.md must not take down every agent in the workspace."""
    from garuda.agents.loader import resolve_system_prompt
    from tests.test_runtime_cli import _main

    bad = _bad_skills(ws)
    selection = sources.select(load_profile("build"), ws)
    names = {s.name for s in selection.skills}
    assert "alpha" in names and "shared" in names
    assert all(isinstance(s.name, str) and isinstance(s.description, str)
               for s in selection.skills)
    assert sorted(entry["path"] for entry in selection.invalid) == sorted(bad)
    assert all(entry["source"] == "project" and entry["reason"] for entry in selection.invalid)

    caplog.clear()
    assert "alpha" in resolve_system_prompt(load_profile("build"), ws)
    for path in bad:
        assert f"skill {path} has invalid front matter" in caplog.text

    code, out = _main(monkeypatch, capsys, "agent", "check", "build", "--json",
                      "--workspace", str(ws))
    found = [d for d in json.loads(out) if d["code"] == "skill.invalid_frontmatter"]
    assert code == 0 and len(found) == len(bad)
    assert all(d["level"] == "warning" for d in found)
    for path in bad:
        assert [d for d in found if f"skill {path} has invalid" in d["message"]]
    assert "Traceback" not in out


def test_the_older_loader_skips_unreadable_skills_too(tmp_path):
    from garuda.skills.loader import SkillFormatError, discover_skills, load_skill

    _skill(tmp_path, "good")
    bad = _bad_skills(tmp_path)
    assert [s.name for s in discover_skills(tmp_path)] == ["good"]
    for path in bad:
        with pytest.raises(SkillFormatError, match=path):
            load_skill(path)
