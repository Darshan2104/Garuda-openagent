"""The runnable examples under ``examples/`` stay valid and runnable.

Each example folder holds a ``README.md`` and a ``garuda.yaml`` (or a script).
These tests load every config with Garuda's own loader, check every documented
``garuda ...`` command against the real parser, and run every flow end to end
on the fake ACP harness: each distinct harness and model pair in the example
becomes its own fake runtime, so a reviewer that is independent in the example
is independent here too. Model, effort and harness-mode options are dropped:
the fake adapter is not a version proven to take them. No model is called.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.interfaces.main import build_parser

REPO = Path(__file__).resolve().parents[1]
EXAMPLES = REPO / "examples"
CONFIGS = sorted(EXAMPLES.glob("*/garuda.yaml"))
EXAMPLE_DIRS = sorted(path for path in EXAMPLES.iterdir() if path.is_dir() and (path / "README.md").is_file())
FAKE_IDS = ("fakea", "fakeb", "fakec", "faked", "fakee")
MODES = "{ask: readonly, edit: smart, judge: auto, everything: yolo}"


def _checker():
    spec = importlib.util.spec_from_file_location("check_docs", REPO / "scripts" / "check_docs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_example_folder_has_a_readme_and_something_to_run():
    assert len(EXAMPLE_DIRS) >= 8
    for folder in EXAMPLE_DIRS:
        assert (folder / "garuda.yaml").is_file() or list(folder.glob("*.py")), folder.name


@pytest.mark.parametrize("path", CONFIGS, ids=lambda p: p.parent.name)
def test_example_config_loads_and_resolves(path):
    doc = gy.load_text(path.read_text(encoding="utf-8"), source=str(path))
    resolved = gy.resolve(doc)
    for name, flow in doc.get("flows", {}).items():
        assert name in resolved.config["flows"]
        assert flow["steps"], name


@pytest.mark.parametrize("folder", EXAMPLE_DIRS, ids=lambda p: p.name)
def test_example_readme_commands_parse(folder):
    checker = _checker()
    parser = build_parser()
    commands = checker._extract_commands(folder / "README.md", REPO)
    errors = [
        f"{item.line}: {error}: {item.command}"
        for item in commands
        for error in checker.validate_documented_command(item.command, parser)
    ]
    assert not errors, errors


@pytest.mark.parametrize("folder", EXAMPLE_DIRS, ids=lambda p: p.name)
def test_example_readme_names_only_flows_and_roles_it_defines(folder):
    config = folder / "garuda.yaml"
    if not config.is_file():
        return
    doc = gy.load_text(config.read_text(encoding="utf-8"))
    readme = (folder / "README.md").read_text(encoding="utf-8")
    for line in readme.splitlines():
        words = line.split()
        if words[:3] == ["garuda", "flow", "run"] and len(words) > 3:
            assert words[3] in doc.get("flows", {}), line
        if "--role" in words:
            assert words[words.index("--role") + 1] in doc["roles"], line


# --- end to end on the fake harness -------------------------------------------


def _fake_config(doc: dict) -> tuple[dict, list[str]]:
    """The example with each harness/model pair on its own fake runtime."""
    pairs: dict[tuple, str] = {}
    roles = {}
    for name, role in doc["roles"].items():
        key = (role["harness"], role.get("model_id"))
        if key not in pairs:
            pairs[key] = FAKE_IDS[len(pairs)]
        fake = {k: v for k, v in role.items() if k not in ("model_id", "effort", "harness_mode")}
        fake["harness"] = pairs[key]
        roles[name] = fake
    config = {**{k: v for k, v in doc.items() if k != "harnesses"}, "roles": roles}
    config.pop("defaults", None)
    return config, list(pairs.values())


def _write_runtimes(ids, command="fake-acp-shim"):
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        "runtimes:\n"
        + "".join(
            f"  - runtime_id: {rid}\n    kind: acp\n    command: [{command}]\n"
            f"    version: '1'\n    setup: shim\n    modes: {MODES}\n"
            for rid in ids
        )
    )


FLOWS = [
    (path, name)
    for path in CONFIGS
    for name in gy.load_text(path.read_text(encoding="utf-8")).get("flows", {})
]


@pytest.mark.parametrize("path, flow", FLOWS, ids=[f"{path.parent.name}-{name}" for path, name in FLOWS])
def test_example_flow_runs_end_to_end_on_the_fake_harness(
    path, flow, tmp_path, monkeypatch, capsys, fake_acp_confinement
):
    from tests.test_runtime_cli import (
        _git_workspace,
        _hard_deadline,
        _install_shim,
        _main,
        _on_path,
    )

    doc = gy.load_text(path.read_text(encoding="utf-8"))
    config, ids = _fake_config(doc)
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="artifacts")
    _write_runtimes(ids)
    gy.user_path().write_text(gy.dump(config))
    confined = _install_shim(tmp_path / "confined-bin", profile="artifacts", approval_kind="execute")
    fake_acp_confinement(*ids, command=str(confined))
    workspace = _git_workspace(tmp_path)

    with _hard_deadline(120):
        code, out = _main(
            monkeypatch, capsys, "flow", "run", flow, "-t", "add a greeting", "--workspace", str(workspace)
        )

    assert code == 0, out
    for step in doc["flows"][flow]["steps"]:
        assert f"[garuda] {step['id']} (attempt 1): done" in out, out
    if any("review" in step for step in doc["flows"][flow]["steps"]):
        assert "review_approved after 1 round(s)" in out, out
    assert json.loads([line for line in out.splitlines() if line.startswith("{")][-1])["state"] == "completed"


def test_single_agent_example_runs_its_default_role_on_the_fake_harness(tmp_path, monkeypatch, capsys):
    from tests.test_runtime_cli import _git_workspace, _install_shim, _main, _on_path

    path = EXAMPLES / "single-agent-claude" / "garuda.yaml"
    doc = gy.load_text(path.read_text(encoding="utf-8"))
    config, ids = _fake_config(doc)
    config["defaults"] = doc["defaults"]
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="success")
    _write_runtimes(ids)
    gy.user_path().write_text(gy.dump(config))
    workspace = _git_workspace(tmp_path)

    code, out = _main(monkeypatch, capsys, "run", "-t", "summarize", "--workspace", str(workspace))

    assert code == 0, out


def test_python_sdk_example_runs_on_the_fake_harness(tmp_path, monkeypatch):
    from tests.test_runtime_cli import _git_workspace, _install_shim

    _install_shim(tmp_path / "bin", profile="success")
    _write_runtimes(["fakea"])
    workspace = _git_workspace(tmp_path)
    env = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO),
    }
    result = subprocess.run(
        [
            sys.executable,
            str(EXAMPLES / "python-sdk" / "run_agent.py"),
            "--workspace",
            str(workspace),
            "--runtime",
            "fakea",
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "success: True" in result.stdout
    assert "turn 2:" in result.stdout
