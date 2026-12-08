"""Docs contract checks for issue #9 (P0.3).

CI fails on broken local docs links and unexpected nested README files, and
release docs must not claim a hand-maintained test count. The checks never
fetch remote URLs. Fixture tests below prove each check can fail; the
``test_repo_*`` tests run the same logic against the real repository, which is
also exercised by ``python scripts/check_docs.py`` in CI.
"""

import argparse
import builtins
import importlib.util
import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
CHECKER_PATH = REPO_ROOT / "scripts" / "check_docs.py"
DIAGRAM_CHECKER_PATH = REPO_ROOT / "scripts" / "check_diagram_links.py"


def _load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checker = _load_script("check_docs", CHECKER_PATH)
diagram_checker = _load_script("check_diagram_links", DIAGRAM_CHECKER_PATH)


def test_broken_link_fixture_fails():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "a.md").write_text("[missing](missing.md)\n")
        broken = checker.find_broken_local_links(root)
        assert len(broken) == 1
        assert "a.md -> missing.md" in broken[0]


def test_valid_relative_link_fixture_passes(tmp_path):
    (tmp_path / "b.md").write_text("# B\n")
    (tmp_path / "a.md").write_text("[b](b.md) [section](b.md#section)\n")
    assert checker.find_broken_local_links(tmp_path) == []


def test_remote_links_are_skipped_never_fetched(tmp_path):
    (tmp_path / "a.md").write_text(
        "[web](https://example.com/does-not-exist-12345)\n"
        "[mail](mailto:someone@example.com)\n"
        "[anchor](#section)\n"
    )
    assert checker.find_broken_local_links(tmp_path) == []


def test_nested_readme_fixture_fails(tmp_path):
    (tmp_path / "README.md").write_text("# root\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "README.md").write_text("# nested\n")
    assert checker.find_nested_readmes(tmp_path) == ["sub/README.md"]


def test_root_readme_only_passes(tmp_path):
    (tmp_path / "README.md").write_text("# root\n")
    assert checker.find_nested_readmes(tmp_path) == []


def test_test_count_claim_fixture_fails(tmp_path):
    (tmp_path / "README.md").write_text("With 1131 tests passing throughout.\n")
    claims = checker.find_test_count_claims(tmp_path)
    assert len(claims) == 1
    assert "1131 tests" in claims[0]


def test_archive_test_counts_are_excluded(tmp_path):
    archived = tmp_path / "docs" / "archive"
    archived.mkdir(parents=True)
    (archived / "old.md").write_text("504 tests passing.\n")
    assert checker.find_test_count_claims(tmp_path) == []


def test_duplicate_table_row_fixture_fails(tmp_path):
    (tmp_path / "README.md").write_text(
        "| Command | Use |\n"
        "|---|---|\n"
        "| `garuda run` | Run a task. |\n"
        "| `garuda run` | Run a task. |\n"
    )
    duplicates = [
        error for error in checker.check(tmp_path) if error.startswith("duplicate table row:")
    ]
    assert len(duplicates) == 1
    assert "README.md:4" in duplicates[0]
    assert "first at line 3" in duplicates[0]


def test_duplicate_rows_are_scoped_to_one_table(tmp_path):
    (tmp_path / "README.md").write_text(
        "| Name | Value |\n"
        "|---|---|\n"
        "| same | row |\n"
        "\n"
        "| Name | Value |\n"
        "|---|---|\n"
        "| same | row |\n"
    )
    assert checker.find_duplicate_table_rows(tmp_path) == []


def test_blank_line_cannot_silently_detach_feature_rows(tmp_path, capsys):
    reference = tmp_path / "docs" / "reference"
    reference.mkdir(parents=True)
    (reference / "features.md").write_text(
        "| Feature | Description |\n"
        "|---|---|\n"
        "| Web source provenance | Source evidence |\n"
        "\n"
        "| Python outlines | AST metadata |\n"
        "| Optional Python debugger | Local debugpy |\n"
        "| Confined Python cells | Bounded aggregation |\n"
    )

    assert checker.main(["--root", str(tmp_path)]) == 1
    output = capsys.readouterr().out
    assert "docs/reference/features.md:5" in output
    assert "table" in output and "delimiter" in output


@pytest.mark.parametrize("fence", ["````", "~~~~"])
def test_table_check_accepts_separate_tables_and_ignores_fenced_examples(tmp_path, fence):
    (tmp_path / "README.md").write_text(
        "| Name | Value |\n"
        "|:---|---:|\n"
        "| same | row |\n\n"
        f"{fence}text\n"
        "| example | without a delimiter |\n\n"
        "| another | example |\n"
        "```\n"  # A shorter or different fence must not close this block.
        "| still | example data |\n"
        f"{fence}\n\n"
        "| Name | Value |\n"
        "|---|---|\n"
        "| same | row |\n"
    )
    assert checker.find_orphan_table_rows(tmp_path) == []


@pytest.mark.parametrize("path", ["docs/ARCHITECTURE.md", "docs/MODULES.md"])
def test_owned_acp_docs_explain_container_owner_and_image_requirement(path):
    # This is the published security contract, not a grep of runtime source.
    paragraphs = (REPO_ROOT / path).read_text().split("\n\n")
    paragraph = next(
        " ".join(part.split()) for part in paragraphs if "Owned ACP read-only" in part
    )
    assert "DockerRoleOwner" in paragraph
    assert "confinement image" in paragraph
    assert "workspace.readonly_unenforced" in paragraph


@pytest.mark.parametrize(
    "resolved_claim",
    [
        "A session handed to an external runtime cannot come back",
        "SDK `Conversation`",
        "The dashboard still parks approvals outside the P0.17 broker",
    ],
)
def test_backlog_does_not_reopen_resolved_session_contracts(resolved_claim):
    backlog = (REPO_ROOT / "docs" / "BACKLOG.md").read_text()
    headings = [" ".join(heading.split()) for heading in re.findall(r"\*\*(.*?)\*\*", backlog, re.S)]
    assert not any(resolved_claim in heading for heading in headings)


def _fixture_parser():
    parser = argparse.ArgumentParser(prog="garuda")
    commands = parser.add_subparsers(dest="command")
    run = commands.add_parser("run")
    run.add_argument("--mode", choices=["readonly", "rigorous"])
    runtime = commands.add_parser("runtime")
    runtime_commands = runtime.add_subparsers(dest="runtime_command")
    handoff = runtime_commands.add_parser("handoff")
    handoff.add_argument("--session", required=True)
    handoff.add_argument("--to", required=True)
    handoff.add_argument("--confirm", action="store_true")
    return parser


def test_documented_command_validation_accepts_abbreviated_reference():
    errors = checker.validate_documented_command(
        "garuda runtime handoff [--session S] [--to R] [--confirm]",
        _fixture_parser(),
    )
    assert errors == []


def _demo_fixture_parser():
    parser = _fixture_parser()
    commands = checker._subparsers_action(parser)
    commands.add_parser("worker", help=argparse.SUPPRESS)
    commands.add_parser("web", aliases=["dashboard"])
    return parser


def test_public_command_paths_skip_hidden_commands_and_aliases():
    paths = checker.public_command_paths(_demo_fixture_parser())
    assert paths == [
        ("garuda", "run"),
        ("garuda", "runtime"),
        ("garuda", "runtime", "handoff"),
        ("garuda", "web"),
    ]


def test_command_missing_from_use_cases_and_cheat_sheet_is_reported(tmp_path):
    use_cases = tmp_path / "docs" / "use-cases"
    use_cases.mkdir(parents=True)
    (use_cases / "explore.md").write_text("```bash\ngaruda run --mode readonly\n```\n")
    reference = tmp_path / "docs" / "reference"
    reference.mkdir()
    (reference / "cli.md").write_text("```bash\ngaruda web\n```\n")
    (reference / "cheat-sheet.md").write_text(
        "```bash\ngaruda runtime handoff --session S --to R   # preview\n```\n"
    )

    missing = checker.find_undemonstrated_commands(tmp_path, _demo_fixture_parser())

    # The CLI reference alone doesn't count as a demonstration.
    assert missing == ["garuda web"]


def test_documented_command_validation_ignores_trailing_shell_comment():
    parser = _fixture_parser()
    assert checker.validate_documented_command(
        "garuda run --mode readonly   # what's this? a comment", parser
    ) == []
    assert "unknown option" in checker.validate_documented_command(
        "garuda run --missing   # still checked before the comment", parser
    )[0]


def test_documented_command_validation_rejects_unknown_command_flag_and_choice():
    parser = _fixture_parser()
    assert "unknown subcommand" in checker.validate_documented_command(
        "garuda missing", parser
    )[0]
    assert "unknown option" in checker.validate_documented_command(
        "garuda run --missing", parser
    )[0]
    assert "invalid choice" in checker.validate_documented_command(
        "garuda run --mode unsafe", parser
    )[0]


def test_command_extraction_covers_fences_inline_spans_and_wrapping(tmp_path):
    guide = tmp_path / "docs" / "guides" / "guide.md"
    guide.parent.mkdir(parents=True)
    guide.write_text(
        "```bash\n"
        "$ garuda run \\\n"
        "  --mode readonly\n"
        "```\n\n"
        "Use `garuda runtime\n"
        "handoff --confirm` after previewing it.\n"
        "Use ``garuda run --mode readonly`` for inspection.\n"
        "~~~console\n"
        "garuda sessions\n"
        "~~~\n"
    )
    commands = checker.find_documented_commands(tmp_path)
    assert [item.command for item in commands] == [
        "garuda run --mode readonly",
        "garuda runtime handoff --confirm",
        "garuda run --mode readonly",
        "garuda sessions",
    ]


def test_command_extraction_honors_explicit_opt_out(tmp_path):
    guide = tmp_path / "docs" / "guides" / "guide.md"
    guide.parent.mkdir(parents=True)
    guide.write_text(
        "```bash docs-command-ignore\n"
        "garuda proposed --future\n"
        "```\n"
        "Use `garuda <command> --help`. <!-- docs-command-ignore -->\n"
    )
    assert checker.find_documented_commands(tmp_path) == []


def test_command_extraction_includes_new_user_docs_and_excludes_plans(tmp_path):
    docs = tmp_path / "docs"
    plans = docs / "plans"
    tutorials = docs / "tutorials"
    plans.mkdir(parents=True)
    tutorials.mkdir()
    (docs / "index.md").write_text("Use `garuda run`.\n")
    (tutorials / "new.md").write_text("Use `garuda chat`.\n")
    (plans / "future.md").write_text("Use `garuda future`.\n")
    commands = checker.find_documented_commands(tmp_path)
    assert [item.command for item in commands] == ["garuda run", "garuda chat"]


def test_command_extraction_includes_every_builder_choice(tmp_path):
    guide = tmp_path / "docs" / "guides" / "builder.md"
    guide.parent.mkdir(parents=True)
    guide.write_text(
        '<div class="gb" data-garuda-builder data-command="garuda run" markdown>\n'
        '<button data-args="--mode readonly">Read</button>\n'
        '<button data-args="">Default</button>\n'
        "</div>\n"
    )
    commands = checker.find_documented_commands(tmp_path)
    assert [item.command for item in commands] == [
        "garuda run --mode readonly",
        "garuda run",
    ]


def test_invalid_builder_choice_is_reported(tmp_path):
    guide = tmp_path / "docs" / "guides" / "builder.md"
    guide.parent.mkdir(parents=True)
    guide.write_text(
        '<div data-garuda-builder data-command="garuda run">\n'
        '<button data-args="--mode unsafe">Unsafe</button>\n'
        "</div>\n"
    )
    errors = checker.find_invalid_documented_commands(tmp_path, _fixture_parser())
    assert len(errors) == 1
    assert "builder.md:2: invalid choice 'unsafe'" in errors[0]


def test_command_mode_fails_loudly_without_installed_parser(tmp_path, monkeypatch, capsys):
    original_import = builtins.__import__

    def reject_garuda(name, *args, **kwargs):
        if name == "garuda.interfaces.main":
            raise ImportError("package unavailable")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_garuda)
    assert checker.main(["--root", str(tmp_path), "--commands"]) == 2
    assert "cannot import Garuda parser" in capsys.readouterr().err


def test_repo_has_no_broken_local_links():
    assert checker.find_broken_local_links(REPO_ROOT) == []


def test_repo_has_no_nested_readmes():
    assert checker.find_nested_readmes(REPO_ROOT) == []


def test_release_docs_have_no_test_count_claims():
    assert checker.find_test_count_claims(REPO_ROOT) == []


def test_release_docs_have_no_duplicate_table_rows():
    assert checker.find_duplicate_table_rows(REPO_ROOT) == []


def test_release_docs_have_no_orphan_table_rows():
    assert checker.find_orphan_table_rows(REPO_ROOT) == []


def _write_site_page(site, rel, body):
    page = site / rel
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(body)


def _mermaid(*clicks):
    lines = "\n".join(f'  click n{i} &quot;{target}&quot;' for i, target in enumerate(clicks))
    return f'<pre class="mermaid"><code>flowchart LR\n{lines}\n</code></pre>'


def test_diagram_links_resolve_like_a_browser(tmp_path):
    _write_site_page(tmp_path, "index.html", _mermaid("guide/#setup", "#local", "https://example.com/x"))
    _write_site_page(tmp_path, "guide/index.html", '<h2 id="setup">Setup</h2>')
    _write_site_page(
        tmp_path,
        "use-cases/index.html",
        '<h2 id="local">Local</h2>' + _mermaid("explore/#ask", "../guide/#setup"),
    )
    _write_site_page(tmp_path, "use-cases/explore/index.html", '<h2 id="ask">Ask</h2>')
    assert diagram_checker.find_broken_diagram_links(tmp_path) == [
        "index.html: diagram link '#local' has no anchor #local"
    ]


def test_diagram_link_to_missing_page_fails(tmp_path):
    _write_site_page(tmp_path, "index.html", _mermaid("missing/"))
    assert diagram_checker.find_broken_diagram_links(tmp_path) == [
        "index.html: diagram link 'missing/' has no page"
    ]


# --- research flows (#1001): the page states what the code does ------------------------------

RESEARCH_PAGE = REPO_ROOT / "docs" / "workflows" / "research-flows.md"
#: The distribution name in pyproject.toml.
GARUDA_DISTRIBUTION = "garuda-openagent"


def _needs_garuda():
    """Skip in the dependency-free docs job, where Garuda is not installed (only pytest
    is); the main test job installs it and runs these checks against the code. An
    ImportError from inside an installed Garuda is a failure, never a skip."""
    from importlib import metadata

    try:
        metadata.distribution(GARUDA_DISTRIBUTION)
    except metadata.PackageNotFoundError:
        pytest.skip("Garuda is not installed here (the docs job); the test job runs it")


def _between(text, start, end):
    head = text.index(start)
    return text[head:text.index(end, head)]


def test_research_page_is_in_the_nav_and_linked_from_the_workflow_pages():
    nav = (REPO_ROOT / "mkdocs.yml").read_text()
    assert "Research flows: workflows/research-flows.md" in nav
    for page in ("index.md", "defining-flows.md", "starters.md", "examples.md",
                 "prompting.md", "run-watch-resume.md"):
        assert "research-flows.md" in (REPO_ROOT / "docs" / "workflows" / page).read_text(), page


def test_research_page_shows_the_packaged_flow_exactly():
    _needs_garuda()
    import yaml

    from garuda.config import garuda_yaml as gy
    from garuda.flows import packaged

    text = RESEARCH_PAGE.read_text()
    block = _between(text, "```yaml\nresearch:\n", "\n```\n").split("\n", 1)[1]
    shown = gy.load_text("version: 1\nflows:\n" + "\n".join(
        "  " + line if line else line for line in block.splitlines()))["flows"]["research"]
    assert shown == packaged.FLOWS["research"]
    (step,) = yaml.safe_load(block)["research"]["steps"]
    assert step["delegate"]["citer"] == "citer"


def test_research_page_guardrail_matches_the_configuration_reference_word_for_word():
    reference = (REPO_ROOT / "docs" / "reference" / "configuration.md").read_text()
    start, end = "A delegate step's sessions are a guardrail, not confinement.", "\n\n## checks"
    guardrail = _between(reference, start, end).strip()
    assert guardrail in RESEARCH_PAGE.read_text()


def test_research_page_numbers_and_codes_come_from_the_code():
    _needs_garuda()
    from garuda.config import garuda_yaml as gy
    from garuda.flows import artifacts, delegate, prompting

    text = RESEARCH_PAGE.read_text()
    flat = " ".join(text.split())
    assert f"| `delegate.max_workers` | {gy.DELEGATE_DEFAULTS['max_workers']} | " \
           f"{gy.DELEGATE_MAX_WORKERS[0]} to {gy.DELEGATE_MAX_WORKERS[1]} |" in text
    assert f"| `delegate.max_rounds` | {gy.DELEGATE_DEFAULTS['max_rounds']} | " \
           f"{gy.DELEGATE_MAX_ROUNDS[0]} to {gy.DELEGATE_MAX_ROUNDS[1]} |" in text
    assert f"must be at most {gy.DELEGATE_MAX_SESSIONS}" in text
    assert f"at most {prompting.DELEGATE_NOTES_MAX:,} characters" in flat
    assert f"at most {delegate.OBJECTIVE_MAX:,} characters" in text
    assert f"at most {delegate.FIELD_MAX:,} characters" in text
    assert f"at most {artifacts.MAX_ARTIFACT_CHARS:,} characters" in flat
    assert [f"`{key}`" in text for key in prompting.TASK_FIELDS] == [True] * 5
    assert "`r<round>-<id>`" in text and "`default`" in text
    assert delegate.FORCED_MODES == {"claude": "default"} and delegate.WORKER_KINDS == ("fetch",)
    for code in (delegate.ROLE_STOP, delegate.TASKS_STOP, delegate.OUTPUT_STOP,
                 delegate.UNCHECKABLE_STOP, "flow.delegate_verification_unavailable",
                 "flow.no_edits_changed", "flow.step_failed", "flow.quota_wait",
                 "flow.artifact_too_large", "flow.artifact_malformed"):
        assert f"`{code}`" in text, code
    # The rules the page summarizes are the ones Garuda sends.
    for rule in ("a single fact needs 1 subagent", "a comparison 2 to 4",
                 "its own part of the question, with no overlap",
                 "what to find out, the form the answer should take, where to look, and what "
                 "is out of scope",
                 "Stop delegating once the notes answer the question"):
        assert rule.lower() in prompting.LEAD_RULES.lower() and rule.lower() in flat.lower(), rule
    for rule in ("a few brief, general searches to see what is available before narrowing",
                 "primary and authoritative sources",
                 "Run independent searches in parallel", "about 1,200 words",
                 "never invent a source"):
        assert rule.lower() in prompting.WORKER_RULES.lower() and rule.lower() in flat.lower(), rule
    for rule in ("Put a citation after each claim in the summary that a source listed in the "
                 "notes supports", "Mark a claim that no listed source supports as unsupported",
                 "Never add a source that is not listed in the notes"):
        assert rule.lower() in prompting.CITER_RULES.lower() and rule.lower() in flat.lower(), rule
    # The plan's wording, close to the source post, is gone from the page.
    for phrase in ("short, broad queries", "clearly divided responsibilities",
                   "specific objective, an output format"):
        assert phrase not in flat, phrase


def test_research_page_credits_the_source_design_once():
    text = RESEARCH_PAGE.read_text()
    link = "(https://www.anthropic.com/research/multi-agent-research-system)"
    assert text.count(link) == 1
    assert "How we built our multi-agent research system" in text
