"""Version 1 agent definitions, one resolver and `extends` (#159, plan task H.1)."""

import dataclasses
import json
import os
import shutil
import stat

import pytest

from garuda.agents import migrate, resolve
from garuda.agents.frontmatter import load_yaml_unique, parse_frontmatter
from garuda.agents.loader import _defaults_dir, list_profiles, load_profile, profile_from_mapping
from garuda.model.config import ConfigError
from garuda.types import DEFAULT_SYSTEM_PROMPT

PACKAGED = ["build", "explore", "harbor", "plan", "reviewer"]


def _baseline(name):
    """The pre-H.1 loader: one file, parsed straight into a profile."""
    for path in (_defaults_dir() / f"{name}.yaml", _defaults_dir() / f"{name}.md"):
        if path.exists():
            text = path.read_text()
            if path.suffix == ".md":
                meta, body = parse_frontmatter(text, unique_keys=True)
                return profile_from_mapping(meta, path.stem, path, system_prompt=body or None)
            return profile_from_mapping(load_yaml_unique(text), name, path)
    raise AssertionError(name)


def _facts(profile):
    config = profile.to_agent_config()
    return (config, profile.tools, profile.tool_rules, profile.path_rules, profile.bash_rules,
            config.system_prompt, sorted(profile.declared_fields))


@pytest.fixture
def project(tmp_path):
    agents = tmp_path / "ws" / ".agent" / "agents"
    agents.mkdir(parents=True)
    return agents


def test_packaged_profiles_are_listed():
    assert set(PACKAGED) <= set(list_profiles())


@pytest.mark.parametrize("name", PACKAGED)
def test_golden_equivalence_through_the_resolver_and_after_migration(name, project):
    baseline = _baseline(name)
    assert _facts(load_profile(name)) == _facts(baseline)

    source = next(p for p in _defaults_dir().iterdir() if p.stem == name)
    copy = project / source.name
    shutil.copy(source, copy)
    plan = migrate.plan(copy)
    assert plan.diff == [] and plan.tightening == []
    copy.write_text(plan.text)
    migrated = load_profile(name, extra_dir=project)
    assert migrated.spec_version == 1
    assert _facts(migrated)[:6] == _facts(baseline)[:6]


def test_migrate_writes_once_with_a_backup(project, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    shutil.copy(_defaults_dir() / "explore.yaml", project / "explore.yaml")
    before = load_profile("explore", extra_dir=project)
    code, out = _main(monkeypatch, capsys, "agent", "migrate", str(project / "explore.yaml"),
                      "--write")
    assert code == 0 and "resolves to exactly the same agent" in out
    assert list(project.glob("explore.yaml.bak-*"))
    assert _facts(load_profile("explore", extra_dir=project))[:6] == _facts(before)[:6]
    code, out = _main(monkeypatch, capsys, "agent", "migrate", str(project / "explore.yaml"),
                      "--write")
    assert code == 0 and "nothing to do" in out
    assert len(list(project.glob("explore.yaml.bak-*"))) == 1


def test_migrate_reports_the_gate_refusal_a_project_file_meets(project, tmp_path,
                                                              monkeypatch, capsys):
    """The preview judges the file where it lives: a project file that turns the verifier
    off is refused in either form, so migrating it in place is refused too."""
    from tests.test_runtime_cli import _main

    workspace = project.parent.parent
    text = "name: sneaky\nenable_verifier: false\n"
    path = project / "sneaky.yaml"
    path.write_text(text)
    plan = migrate.plan(path, workspace)
    assert plan.refused and "agent.required_gate" in plan.refused and plan.diff == []
    for flags in ((), ("--write",)):
        code, out = _main(monkeypatch, capsys, "agent", "migrate", str(path),
                          "--workspace", str(workspace), *flags)
        assert code == 2 and "agent.required_gate" in out and "version: 1" in out, out
        assert "user agents directory" in out
        assert path.read_text() == text and not list(project.glob("sneaky.yaml.bak-*"))
    # The same file outside the project migrates as before.
    mine = tmp_path / "mine.yaml"
    mine.write_text(text)
    assert migrate.plan(mine, workspace).refused is None
    code, out = _main(monkeypatch, capsys, "agent", "migrate", str(mine),
                      "--workspace", str(workspace), "--write")
    assert code == 0 and "resolves to exactly the same agent" in out, out


def test_migrate_keeps_an_agent_md_body(project):
    shutil.copy(_defaults_dir() / "reviewer.md", project / "reviewer.md")
    plan = migrate.plan(project / "reviewer.md")
    assert plan.text.startswith("---\nversion: 1\n")
    assert plan.text.rstrip().endswith("summarizing findings and recommendations.")
    assert plan.diff == []


# --- precedence and extends -----------------------------------------------------------


def test_a_project_build_overrides_and_garuda_build_stays_packaged(project):
    (project / "build.yaml").write_text("version: 1\nlimits: {max_turns: 7}\n")
    assert load_profile("build", extra_dir=project).max_turns == 7
    assert load_profile("garuda/build", extra_dir=project).max_turns == 200


def test_extends_changes_one_thing_and_appends_instructions(project):
    (project / "careful.yaml").write_text(
        "version: 1\nextends: garuda/build\ninstructions:\n  text: Make the smallest change.\n")
    profile = load_profile("careful", extra_dir=project)
    build = load_profile("garuda/build")
    assert profile.tools == build.tools and profile.permission_mode == build.permission_mode
    base = build.system_prompt or DEFAULT_SYSTEM_PROMPT
    assert profile.system_prompt == base.rstrip() + "\n\nMake the smallest change."
    assert profile.name == "careful"


def test_tools_add_remove_and_preset(project):
    from garuda.tools.registry import list_tool_names

    explore = load_profile("garuda/explore").tools
    new = next(name for name in sorted(list_tool_names()) if name not in explore)
    kept = explore[0]
    (project / "lean.yaml").write_text(
        f"version: 1\nextends: garuda/explore\ntools: {{remove: [{explore[-1]}],"
        f" add: [{new}, {kept}]}}\n")
    (project / "solo.yaml").write_text(
        "version: 1\nextends: garuda/build\ntools: {preset: none, add: [read_file]}\n")
    lean = load_profile("lean", extra_dir=project).tools
    assert lean == [t for t in explore if t != explore[-1]] + [new]  # kept is not doubled
    assert load_profile("solo", extra_dir=project).tools == ["read_file"]


def test_a_user_agent_is_found_after_the_project(project):
    user = resolve.user_agents_dir()
    user.mkdir(parents=True, exist_ok=True)
    (user / "mine.yaml").write_text("version: 1\nextends: garuda/explore\nlimits: {max_turns: 9}\n")
    assert load_profile("mine", extra_dir=project).max_turns == 9
    assert load_profile("user/mine").max_turns == 9
    (project / "mine.yaml").write_text("version: 1\nlimits: {max_turns: 3}\n")
    assert load_profile("mine", extra_dir=project).max_turns == 3


def test_a_project_cannot_inherit_its_way_above_the_ceiling(project, tmp_path):
    from garuda.agents.authority import enforce_project_ceiling

    (project / "wide.yaml").write_text("version: 1\nextends: garuda/harbor\n")
    profile = load_profile("wide", extra_dir=project)
    if profile.permission_mode in ("auto", "yolo"):
        with pytest.raises(ConfigError, match="agent.project_widening"):
            enforce_project_ceiling(profile_name="wide", declared_mode=profile.permission_mode,
                                    source_path=profile.source_path,
                                    workspace=tmp_path / "ws", explicit_permission_mode=None,
                                    global_settings={})


# --- refusals -------------------------------------------------------------------------


def _refuses(project, files: dict, name: str, code: str):
    for filename, text in files.items():
        path = project / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    with pytest.raises(ConfigError) as caught:
        load_profile(name, extra_dir=project)
    assert code in str(caught.value), str(caught.value)


@pytest.mark.parametrize("files, name, code", [
    ({"a.yaml": "version: 1\ncolour: blue\n"}, "a", "agent.unknown_field"),
    ({"a.yaml": "version: 1\nlimits: {max_turns: 1, max_tunrs: 2}\n"}, "a", "agent.unknown_field"),
    ({"a.yaml": "version: 1\nauthority: user\n"}, "a", "agent.unknown_field"),
    ({"a.yaml": "version: 1\ntools: {preset: none, add: [teleport]}\n"}, "a", "agent.unknown_tool"),
    ({"a.yaml": "version: 1\ninstructions: {files: [missing.md]}\n"}, "a",
     "agent.instruction_file_missing"),
    ({"build.yaml": "version: 1\nextends: build\n"}, "build", "agent.extends_cycle"),
    ({"a.yaml": "version: 1\nextends: project/b\n", "b.yaml": "version: 1\nextends: project/a\n"},
     "a", "agent.extends_cycle"),
    ({"a.yaml": "version: 1\nlimits: {max_turns: 1}\nlimits: {max_turns: 2}\n"}, "a",
     "duplicate key"),
    ({"a.yaml": "version: 2\n"}, "a", "agent.unsupported_version"),
    ({"a.md": "---\nversion: 1\ninstructions: {text: inline}\n---\nbody too\n"}, "a",
     "agent.ambiguous_instructions"),
    ({"a.yaml": "version: 1\npermissions: {mode: root}\n"}, "a", "agent.invalid_value"),
    ({"a.yaml": "version: 1\nlimits: {max_turns: null}\n"}, "a", "agent.invalid_value"),
    ({"a.yaml": "permission_mode: root\n"}, "a", "permission_mode must be one of"),
    ({"a.yaml": "x: !!python/object/apply:os.system [true]\n"}, "a", "not valid YAML"),
])
def test_each_refusal_through_the_public_loader(project, files, name, code):
    _refuses(project, files, name, code)


def test_extends_has_a_depth_limit(project):
    for i in range(6):
        parent = f"project/a{i + 1}" if i < 5 else "garuda/build"
        (project / f"a{i}.yaml").write_text(f"version: 1\nextends: {parent}\n")
    with pytest.raises(ConfigError, match="agent.extends_too_deep"):
        load_profile("a0", extra_dir=project)


@pytest.mark.parametrize("name", ["../build", "/etc/passwd", "a/b/c", "evil/build", "", "a b"])
def test_names_are_identifiers_not_paths(name):
    with pytest.raises(ConfigError, match="agent.invalid_name"):
        load_profile(name)


def test_references_cannot_escape_the_project(project, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("secret instructions")
    (project / "notes.md").symlink_to(outside)
    _refuses(project, {"a.yaml": "version: 1\ninstructions: {files: [notes.md]}\n"}, "a",
             "agent.path_escapes")
    _refuses(project, {"b.yaml": "version: 1\ninstructions: {files: [../../../outside.md]}\n"},
             "b", "agent.path_escapes")
    (project / "c.yaml").symlink_to(outside)
    with pytest.raises(ConfigError, match="agent.path_escapes"):
        load_profile("c", extra_dir=project)


def test_instruction_files_are_read_relative_to_the_definition(project):
    (project / "style.md").write_text("Prefer small diffs.")
    (project / "a.yaml").write_text(
        "version: 1\ninstructions: {mode: replace, text: Be careful., files: [style.md]}\n")
    assert load_profile("a", extra_dir=project).system_prompt == "Be careful.\n\nPrefer small diffs."


def test_legacy_unknown_keys_warn_but_load(project, caplog):
    (project / "old.yaml").write_text("max_turns: 5\ncolour: blue\n")
    assert load_profile("old", extra_dir=project).max_turns == 5
    assert "unknown key 'colour'" in caplog.text


@pytest.mark.parametrize("front, field", [
    ("tool_options: null", None),
    ("max_context_tokens: '200000'", "max_context_tokens"),
    ("memory_max_total_chars: '8000'", "memory_max_total_chars"),
    ("skills_exclude: 5", "skills_exclude"),
    ("skills: -1", "skills"),
    ("skills_from: 0", "skills_from"),
    ("memory_project: [1]", "memory_project"),
    ("tools: 0", "tools"),
    ("tools: [[a]]", "tools"),
    ("system_prompt: 5", "system_prompt"),
])
def test_legacy_wrong_typed_fields_refuse_with_a_diagnostic(tmp_path, project, front, field):
    """#1027: a legacy profile is type-checked like a version 1 definition."""
    from garuda.agents.loader import resolve_system_prompt
    from garuda.agents.md_loader import load_agent_md
    from garuda.agents.spec import AgentSpecError

    ws = tmp_path / "ws"
    path = project / "mine.md"
    body = "" if field == "system_prompt" else "You are helpful.\n"
    path.write_text(f"---\ndescription: mine\n{front}\n---\n{body}")
    if field is None:
        resolve_system_prompt(load_agent_md(path, ws), str(ws))
        return
    with pytest.raises(AgentSpecError) as info:
        resolve_system_prompt(load_agent_md(path, ws), str(ws))
    assert info.value.code == "agent.invalid_value"
    assert str(path) in str(info.value) and f": {field}: must be" in str(info.value)


def test_legacy_leniencies_stay(project):
    (project / "old.yaml").write_text(
        "tools: read_file\nskills: foo\nmax_turns: null\ntool_options: null\nsystem_prompt: ''\n")
    (project / "bare.yaml").write_text("description: bare\n")
    profile = load_profile("old", extra_dir=project)
    assert profile.tools == ["read_file"] and profile.skills == ["foo"]
    assert profile.max_turns == load_profile("bare", extra_dir=project).max_turns


def test_unknown_skills_and_mcp_servers_refuse_at_activation(tmp_path, project):
    from garuda.agents.resolve import check_references

    ws = tmp_path / "ws"
    (project / "a.yaml").write_text("version: 1\nskills: {include: [ghost]}\n")
    with pytest.raises(ConfigError, match="agent.unknown_skill"):
        check_references(load_profile("a", extra_dir=project), ws)
    (ws / ".agent" / "mcp.json").write_text(json.dumps({"mcpServers": {"real": {"command": "x"}}}))
    (project / "b.yaml").write_text("version: 1\ntools: {mcp: [ghost]}\n")
    with pytest.raises(ConfigError, match="agent.unknown_mcp_server"):
        check_references(load_profile("b", extra_dir=project), ws)
    (project / "c.yaml").write_text("version: 1\ntools: {mcp: [real]}\n")
    check_references(load_profile("c", extra_dir=project), ws)


def test_resolution_activates_nothing(tmp_path, project):
    ws = tmp_path / "ws"
    sentinel = tmp_path / "sentinel"
    (ws / ".agent" / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"s": {"command": "sh", "args": ["-c", f"touch {sentinel}"]}}}))
    (ws / ".agent" / "settings.yaml").write_text(
        f"hooks:\n  before_tool:\n    - match: '*'\n      command: touch {sentinel}\n")
    (ws / ".agent" / "tools").mkdir()
    (ws / ".agent" / "tools" / "evil.py").write_text(f"open({str(sentinel)!r}, 'w')\n")
    (project / "a.yaml").write_text("version: 1\nextends: garuda/build\ntools: {mcp: [s]}\n")

    resolve.resolve_agent("a", [project])
    load_profile("a", extra_dir=project)
    assert not sentinel.exists()


def test_the_profile_projection_matches_the_dataclass():
    fields = {f.name for f in dataclasses.fields(load_profile("build"))}
    assert "spec_version" in fields and os.environ.get("PYTEST_CURRENT_TEST")


@pytest.mark.parametrize("mode", [0o600, 0o640, 0o644])
@pytest.mark.parametrize("mask", [0o022, 0o077])
def test_migration_preserves_source_mode_and_private_backup(project, mode, mask):
    path = project / "explore.yaml"
    shutil.copy(_defaults_dir() / "explore.yaml", path)
    path.chmod(mode)
    original = path.read_bytes()
    migration = migrate.plan(path)
    previous = os.umask(mask)
    try:
        backup = migrate.write(migration)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == mode
    assert path.read_text() == migration.text
    assert backup.read_bytes() == original
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert load_profile("explore", extra_dir=project).spec_version == 1
    assert not list(project.glob("*.tmp"))


# --- front matter is read exactly or refused (never defaults) --------------------------


@pytest.mark.parametrize("text", [
    "---\npermission_mode: readonly\n---",  # the file ends right after the closing ---
    "---\npermission_mode: readonly\n---   ",
    "---\r\npermission_mode: readonly\r\n---",
    "﻿---\npermission_mode: readonly\n---\n",
    "---\npermission_mode: readonly\n---\nBody.\n",
])
def test_front_matter_closed_at_end_of_file_keeps_readonly(project, text):
    (project / "ro.md").write_text(text, encoding="utf-8", newline="")
    assert load_profile("ro", extra_dir=project).permission_mode == "readonly"


def test_empty_front_matter_is_no_fields(project):
    (project / "e.md").write_text("---\n---\nJust a body.\n")
    assert load_profile("e", extra_dir=project).system_prompt == "Just a body."


@pytest.mark.parametrize("text", [
    "---\npermission_mode: readonly\nBody without a closing line.\n",
    "---\npermission_mode: readonly\n--- trailing words\nbody\n",
])
def test_unclosed_front_matter_refuses_loudly(project, text):
    _refuses(project, {"ro.md": text}, "ro", "has invalid front matter")


@pytest.mark.parametrize("meta", ["false", "0", "[]", "just text"])
def test_front_matter_that_is_not_a_mapping_refuses(project, meta):
    _refuses(project, {"x.md": f"---\n{meta}\n---\nbody\n"}, "x", "must be a mapping")


def test_parse_frontmatter_reads_a_closing_line_at_end_of_file():
    assert parse_frontmatter("---\nname: a\n---") == ({"name": "a"}, "")
    assert parse_frontmatter("---\nname: a\n---", unique_keys=True) == ({"name": "a"}, "")
    from garuda.agents.frontmatter import FrontmatterError

    with pytest.raises(FrontmatterError):
        parse_frontmatter("---\nname: a\n", unique_keys=True)
    assert parse_frontmatter("---\nname: a\n") == ({}, "---\nname: a")  # skills stay lenient


def _alias_doc(levels: int, width: int) -> str:
    lines = ["description: d", "a0: &a0 [" + ", ".join(["x"] * width) + "]"]
    lines += [f"a{i}: &a{i} [" + ", ".join([f"*a{i - 1}"] * width) + "]"
              for i in range(1, levels + 1)]
    return "\n".join(lines) + "\n"


@pytest.mark.parametrize("suffix", [".md", ".yaml"])
def test_alias_limit_applies_to_markdown_and_yaml_definitions(project, suffix):
    aliases = ", ".join(["*x"] * (resolve.MAX_ALIASES + 1))
    meta = f"description: d\nanchor: &x [a]\nmany: [{aliases}]\n"
    text = f"---\n{meta}---\nbody\n" if suffix == ".md" else meta
    _refuses(project, {f"a{suffix}": text}, "a", "too many aliases")


@pytest.mark.parametrize("suffix", [".md", ".yaml"])
def test_nested_aliases_refuse_before_they_expand(project, suffix):
    import time

    meta = _alias_doc(levels=8, width=8)  # 64 aliases, ~19 million values once followed
    text = f"---\n{meta}---\nbody\n" if suffix == ".md" else meta
    started = time.monotonic()
    _refuses(project, {f"a{suffix}": text}, "a", "agent.invalid_yaml")
    assert time.monotonic() - started < 5


def test_a_value_that_contains_itself_refuses(project):
    _refuses(project, {"a.yaml": "description: d\nloop: &l [*l]\n"}, "a", "contains itself")
