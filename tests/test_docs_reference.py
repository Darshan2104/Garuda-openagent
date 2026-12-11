"""The reference pages cover what the code offers.

* ``docs/reference/cli.md`` has a ``### `garuda …` `` section for every public
  command, and that section names every public flag the command accepts. A
  flag row in a section's table must be one the command accepts.
* ``docs/reference/troubleshooting.md`` names every error and stop code the
  package can emit.
* ``docs/reference/configuration.md`` has a row for every key
  ``garuda/config/garuda_yaml.py`` accepts.

Both lists are read from the code (the argparse parser and the package's
source), so a new command, flag or code fails here until it is documented.
"""

from __future__ import annotations

import argparse
import ast
import pathlib
import re

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
CLI_DOC = REPO_ROOT / "docs" / "reference" / "cli.md"
CONFIG_DOC = REPO_ROOT / "docs" / "reference" / "configuration.md"
GARUDA_YAML = REPO_ROOT / "garuda" / "config" / "garuda_yaml.py"
TROUBLESHOOTING_DOC = REPO_ROOT / "docs" / "reference" / "troubleshooting.md"
PACKAGE = REPO_ROOT / "garuda"

# --- CLI reference -------------------------------------------------------------------

HEADING_RE = re.compile(r"^(?P<level>#{2,6})\s+(?P<title>.+?)\s*$")
COMMAND_HEADING_RE = re.compile(r"^`(?P<command>garuda(?: [a-z][a-z0-9_-]*)*)`")
FLAG_RE = re.compile(r"(?<![\w-])(--?[a-zA-Z][\w-]*)")
FLAG_ROW_RE = re.compile(r"^\|\s*`(?P<cell>-[^`]*)`")


def _subparsers(parser: argparse.ArgumentParser):
    return next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)


def public_commands(parser, path=("garuda",)):
    """``{command path: parser}`` for every public command, aliases and hidden skipped.

    A group is a command of its own only when it takes flags besides its subcommands
    (``garuda sessions``); ``garuda flow`` alone does nothing to document.
    """
    found = {}
    sub = _subparsers(parser)
    if sub is None:
        return found
    hidden = {c.dest for c in sub._choices_actions if c.help == argparse.SUPPRESS}
    seen = set()
    for name, child in sub.choices.items():
        if name in hidden or id(child) in seen:
            continue
        seen.add(id(child))
        if _subparsers(child) is None or public_flags(child):
            found[" ".join((*path, name))] = child
        found.update(public_commands(child, (*path, name)))
    return found


def command_paths(parser, path=("garuda",)) -> set[str]:
    """Every public command path, groups included."""
    paths = {" ".join(path)}
    sub = _subparsers(parser)
    if sub is not None:
        hidden = {c.dest for c in sub._choices_actions if c.help == argparse.SUPPRESS}
        for name, child in sub.choices.items():
            if name not in hidden:
                paths |= command_paths(child, (*path, name))
    return paths


def public_flags(parser: argparse.ArgumentParser) -> set[str]:
    flags = set()
    for action in parser._actions:
        if isinstance(action, argparse._HelpAction) or action.help == argparse.SUPPRESS:
            continue
        flags.update(action.option_strings)
    return flags


def accepted_flags(parser: argparse.ArgumentParser) -> set[str]:
    return set(parser._option_string_actions)


def command_sections(text: str) -> dict[str, str]:
    """``{command: body}`` for each ``### `garuda …` `` heading, up to the next heading."""
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        heading = HEADING_RE.match(line)
        if heading:
            match = COMMAND_HEADING_RE.match(heading.group("title"))
            current = sections.setdefault(match.group("command"), []) if match else None
            continue
        if current is not None:
            current.append(line)
    return {command: "\n".join(lines) for command, lines in sections.items()}


def cli_reference_gaps(text: str, parser: argparse.ArgumentParser) -> list[str]:
    commands = public_commands(parser)
    sections = command_sections(text)
    gaps = []
    for command, child in commands.items():
        body = sections.get(command)
        if body is None:
            gaps.append(f"{command}: no section")
            continue
        named = set(FLAG_RE.findall(body))
        for flag in sorted(public_flags(child)):
            if flag.startswith("--") and flag not in named:
                gaps.append(f"{command}: {flag} not documented")
        accepted = accepted_flags(child)
        for line in body.splitlines():
            row = FLAG_ROW_RE.match(line.strip())
            if not row:
                continue
            for flag in FLAG_RE.findall(row.group("cell")):
                if flag not in accepted:
                    gaps.append(f"{command}: documents {flag}, which it does not accept")
        examples = re.findall(r"^\s*```[a-z]*\n(.*?)^\s*```", body, re.M | re.S)
        if not any(re.search(rf"^\s*{re.escape(command)}(?:\s|$)", block, re.M) for block in examples):
            gaps.append(f"{command}: no example")
    known = command_paths(parser)
    for command in sections:
        if command not in known:
            gaps.append(f"{command}: documented but not a public command")
    return gaps


def _parser():
    from garuda.interfaces.main import build_parser

    return build_parser()


def test_cli_reference_documents_every_command_and_flag():
    gaps = cli_reference_gaps(CLI_DOC.read_text(encoding="utf-8"), _parser())
    assert not gaps, "docs/reference/cli.md is out of date:\n" + "\n".join(gaps)


def _toy_parser():
    parser = argparse.ArgumentParser(prog="garuda")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run")
    run.add_argument("-t", "--task")
    run.add_argument("--json", action="store_true")
    run.add_argument("--secret", help=argparse.SUPPRESS)
    sub.add_parser("__worker", help=argparse.SUPPRESS)
    return parser


def test_cli_gap_check_reports_missing_and_stale_entries():
    text = (
        "## Run\n\n### `garuda run`\n\n| Flag | Use |\n|---|---|\n"
        "| `-t, --task TEXT` | Task |\n| `--old` | Gone |\n\n"
        "```bash\ngaruda run -t hi\n```\n\n### `garuda gone`\n\nText.\n"
    )
    gaps = cli_reference_gaps(text, _toy_parser())
    assert "garuda run: --json not documented" in gaps
    assert "garuda run: documents --old, which it does not accept" in gaps
    assert "garuda gone: documented but not a public command" in gaps
    assert not any("--secret" in gap or "__worker" in gap for gap in gaps)


def test_cli_gap_check_passes_a_complete_section():
    text = (
        "### `garuda run`\n\n| Flag | Use |\n|---|---|\n| `-t, --task TEXT` | Task |\n"
        "| `--json` | JSONL |\n\n```bash\ngaruda run -t hi --json\n```\n"
    )
    assert cli_reference_gaps(text, _toy_parser()) == []


# --- error and stop codes ------------------------------------------------------------

#: Namespaces whose ``<namespace>.<name>`` string literals are error, refusal or
#: stop codes. Configuration paths share the dotted shape; namespaces that only
#: name configuration (``context.``, ``tools.``, ``limits.``…) are left out here.
CODE_NAMESPACES = frozenset(
    {
        "acp",
        "admission",
        "agent",
        "approval",
        "background",
        "capacity",
        "checkpoint",
        "cleanup",
        "config",
        "consult",
        "fanout",
        "flow",
        "fork",
        "git",
        "harness",
        "hook",
        "init",
        "integration",
        "lease",
        "ledger",
        "mcp",
        "memory",
        "mode",
        "model",
        "owner",
        "params",
        "permission",
        "publication",
        "recipe",
        "reminder",
        "role",
        "run",
        "runtime",
        "sdk",
        "serve",
        "server",
        "session",
        "settings",
        "skill",
        "snapshot",
        "spend",
        "starter",
        "storage",
        "task",
        "verification",
        "worker",
        "workspace",
        "worktree",
    }
)

#: Literals in those namespaces that are not codes: configuration and agent field
#: paths, trace attribute names, and prefixes a code is built from.
NOT_CODES = frozenset(
    {
        "config.env",  # a fixture file name in the evaluation suite
        "workspace.retiring",  # a staging directory name, never reported
        "acp.rpc_",  # prefix of acp.rpc_<number>, documented as a pattern
        "flow.quota",  # prefix test for flow.quota_wait and friends
        "flow.step_",  # prefix test for the flow.step_* stops
        "flow.steps",  # configuration path
        "memory.context_pack",
        "memory.max_chars",
        "memory.max_total_chars",
        "memory.notes",
        "memory.project",
        "memory.project_mode",
        "memory.user",
        "model.binding",
        "model.binding_role",
        "model.call_purpose",
        "model.collection",
        "model.effort",
        "model.max_output_tokens",
        "model.thinking_budget_tokens",
        "session.id",
        "session.success",
        "session.turns",
        "settings.capacity",
        "settings.runtimes",
        "verification.approved",
        "workspace.kind",
    }
)

CODE_RE = re.compile(r"^[a-z][a-z_]*\.[a-z][a-z0-9_]*$")
FILE_NAME_RE = re.compile(r"\.(md|json|jsonl|txt|ya?ml|toml|lock|sock|cfg|ini|py|log)$")
#: A code that leads a printed message: ``"Error: flow.running: …"``.
MESSAGE_CODE_RE = re.compile(r"(?:^|Error: |error: )(([a-z][a-z_]*)\.[a-z][a-z0-9_]*): ")


def _strings(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def emitted_codes(package: pathlib.Path = PACKAGE) -> dict[str, str]:
    """``{code: first file}`` for every code literal in the package."""
    codes: dict[str, str] = {}
    for path in sorted(package.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(package.parent).as_posix()
        for value in _strings(tree):
            found = {
                code for code, namespace in MESSAGE_CODE_RE.findall(value) if namespace in CODE_NAMESPACES
            }
            if (
                CODE_RE.match(value)
                and not FILE_NAME_RE.search(value)
                and value.split(".", 1)[0] in CODE_NAMESPACES
            ):
                found.add(value)
            for code in found - NOT_CODES:
                codes.setdefault(code, rel)
    return codes


def undocumented_codes(text: str, codes: dict[str, str]) -> list[str]:
    documented = set(re.findall(r"`([a-z][a-z_]*\.[a-z][a-z0-9_]*)`", text))
    return sorted(f"{code} ({where})" for code, where in codes.items() if code not in documented)


def test_troubleshooting_names_every_emitted_code():
    missing = undocumented_codes(TROUBLESHOOTING_DOC.read_text(encoding="utf-8"), emitted_codes())
    assert not missing, "codes missing from docs/reference/troubleshooting.md:\n" + "\n".join(missing)


def test_code_extraction_finds_literals_and_message_prefixes(tmp_path):
    package = tmp_path / "garuda"
    package.mkdir()
    (package / "mod.py").write_text(
        'raise FlowStopped("flow.step_deadline", "late")\n'
        'print(f"Error: approval.owner_gone: {x}")\n'
        'CONFIG = {"memory.max_chars": 1, "context.max_tokens": 2}\n'
        'NAME = "garuda.yaml"\n'
    )
    codes = emitted_codes(package)
    assert set(codes) == {"flow.step_deadline", "approval.owner_gone"}
    assert undocumented_codes("`flow.step_deadline`", codes) == ["approval.owner_gone (garuda/mod.py)"]


@pytest.mark.parametrize("code", ["flow.step_deadline", "harness.limit_reached"])
def test_known_codes_are_extracted(code):
    assert code in emitted_codes()


# --- garuda.yaml keys ----------------------------------------------------------------


def accepted_config_keys(source: str) -> set[str]:
    """Every literal key a ``_mapping(value, path, allowed)`` call accepts.

    ``allowed`` is a tuple literal or ``tuple(CONSTANT)`` of a module-level dict or
    tuple; a computed ``allowed`` (the user's own role and flow names) is skipped.
    """
    tree = ast.parse(source)
    constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            if isinstance(value, ast.Dict):
                constants[node.targets[0].id] = [k.value for k in value.keys if isinstance(k, ast.Constant)]
            elif isinstance(value, ast.Tuple):
                constants[node.targets[0].id] = [e.value for e in value.elts if isinstance(e, ast.Constant)]
    keys: set[str] = set()
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "_mapping"
            and len(node.args) == 3
        ):
            continue
        allowed = node.args[2]
        if isinstance(allowed, ast.Tuple):
            keys.update(e.value for e in allowed.elts if isinstance(e, ast.Constant))
        elif (
            isinstance(allowed, ast.Call)
            and getattr(allowed.func, "id", None) == "tuple"
            and allowed.args
            and isinstance(allowed.args[0], ast.Name)
        ):
            keys.update(constants.get(allowed.args[0].id, ()))
    keys.update(constants.get("LEGACY_KEYS", ()))
    return keys


def undocumented_config_keys(text: str, keys: set[str]) -> list[str]:
    documented = set()
    for line in text.splitlines():
        cell = re.match(r"^\|\s*`([^`]+)`\s*\|", line)
        if cell:
            documented.add(re.split(r"[.\]\[]+", cell.group(1).rstrip("[]"))[-1])
    return sorted(keys - documented)


def test_configuration_reference_has_a_row_for_every_key():
    keys = accepted_config_keys(GARUDA_YAML.read_text(encoding="utf-8"))
    assert {"harness", "silence_min", "park_timeout_sec", "runtimes"} <= keys
    missing = undocumented_config_keys(CONFIG_DOC.read_text(encoding="utf-8"), keys)
    assert not missing, "keys missing from docs/reference/configuration.md: " + ", ".join(missing)


def test_config_key_check_reports_a_missing_key():
    source = (
        'LIMITS = {"deadline_min": 1}\n'
        "def f(v):\n"
        '    _mapping(v, "x", ("role", "inputs"))\n'
        '    _mapping(v, "y", tuple(LIMITS))\n'
        '    _mapping(v, "z", tuple(v))\n'
    )
    keys = accepted_config_keys(source)
    assert keys == {"role", "inputs", "deadline_min"}
    text = "| `flows.<name>.steps[].role` | x |\n| `flows.<name>.steps[].inputs[]` | y |\n"
    assert undocumented_config_keys(text, keys) == ["deadline_min"]
