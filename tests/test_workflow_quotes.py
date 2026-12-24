"""GitHub workflow files must keep the quotes around their strings.

``release.yml`` once lost every single quote: ``github.event_name == release``
is not a valid condition, and the release version command raised a NameError.
No pull request runs that workflow, so both are checked here.
"""

import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
RELEASE = REPO_ROOT / ".github" / "workflows" / "release.yml"
FILES = sorted(
    path
    for pattern in (".github/workflows/*.y*ml", "action.y*ml", "action/action.y*ml")
    for path in REPO_ROOT.glob(pattern)
)

#: The only names that may start a value in an expression: the contexts and the literals.
KNOWN_NAMES = set(
    "github env vars job jobs steps runner secrets strategy matrix needs inputs"
    " true false null nan infinity".split()
)
#: A name that is neither a property (``.name``) nor a function call (``name(``).
NAME = re.compile(r"(?<![\w.-])[A-Za-z_][\w-]*(?!\s*\(|[\w-])")
#: ``== ''`` that lost its quotes: a comparison with nothing on its right.
NO_RIGHT_SIDE = re.compile(r"[=!]=\s*(?:$|\)|&&|\|\|)")


def _problems(expression):
    text = re.sub(r"'(?:[^']|'')*'", "0", expression)  # quoted strings are fine
    found = [name for name in NAME.findall(text) if name.lower() not in KNOWN_NAMES]
    return found + NO_RIGHT_SIDE.findall(text)


def _expressions(node):
    """Every ``if:`` condition and every ``${{ }}`` in a parsed workflow file."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "if" and isinstance(value, str):
                yield re.sub(r"\$\{\{|\}\}", " ", value)
            else:
                yield from _expressions(value)
    elif isinstance(node, list):
        for item in node:
            yield from _expressions(item)
    elif isinstance(node, str):
        yield from re.findall(r"\$\{\{(.*?)\}\}", node, re.DOTALL)


def test_expressions_keep_the_quotes_around_strings():
    assert RELEASE in FILES
    bad = [
        f"{path.name}: {text.strip()} -> {problems}"
        for path in FILES
        for text in _expressions(yaml.safe_load(path.read_text()))
        if (problems := _problems(text))
    ]
    assert not bad, bad


@pytest.mark.parametrize(
    "source",
    [
        "if: github.event_name == release",
        "if: release != github.event_name",
        "if: ${{ github.event_name == release }}",
        "if: always() && inputs.key !=",
        "if: startsWith(github.ref, refs/tags/)",
        "run: echo ${{ runner.os == Linux && 1 || 2 }}",
        "with: [{name: '${{ inputs.key != }}'}]",
    ],
)
def test_a_lost_quote_is_found(source):
    assert any(_problems(text) for text in _expressions(yaml.safe_load(source)))


@pytest.mark.parametrize(
    "source",
    [
        "if: github.event_name == 'release'",
        "if: always() && steps.run.outputs.flow-id != '' && !cancelled()",
        "if: contains(needs.*.result, 'it''s failed') || inputs.n == 3",
        "if: true",
        "run: echo ${{ toJSON(github) }} ${{ matrix['os'] }} release == release",
    ],
)
def test_a_correct_expression_passes(source):
    assert not any(_problems(text) for text in _expressions(yaml.safe_load(source)))


def test_the_release_tag_check_reads_the_real_version(tmp_path):
    steps = yaml.safe_load(RELEASE.read_text())["jobs"]["build"]["steps"]
    [script] = [step["run"] for step in steps if "tomllib" in step.get("run", "")]
    version = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())["project"]["version"]

    python = tmp_path / "python"  # the workflow says `python`; use the one running this test
    python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    python.chmod(0o755)

    def check(tag):
        return subprocess.run(
            [shutil.which("bash"), "-e", "-c", script],
            cwd=REPO_ROOT,
            env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "TAG": tag},
            capture_output=True,
            text=True,
        )

    right = check(f"v{version}")
    assert right.returncode == 0, right.stdout + right.stderr
    wrong = check("v0.0.0-wrong")
    assert wrong.returncode == 1
    assert f"does not match pyproject.toml version {version}\n" in wrong.stdout
