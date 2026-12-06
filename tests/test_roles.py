"""Exact role resolution: native flags and proven ACP options (#158, plan task C.3)."""

import argparse
import hashlib
import json
import os
import shlex
import stat
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.runtime import roles
from garuda.runtime.roles import RoleRefused

REPO = Path(__file__).resolve().parents[1]


def _user_file(text: str) -> None:
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(text)


def _repo(path: Path) -> Path:
    import subprocess

    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, env=env)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=path, check=True, env=env)
    return path


# --- native ------------------------------------------------------------------------


def test_a_native_role_sets_the_run_like_its_flags(tmp_path):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.interfaces.main import _apply_role

    ws = _repo(tmp_path / "ws")
    _user_file("version: 1\ndefaults: {role: local}\nroles:\n"
               "  local: {harness: native, model_id: ollama/llama3, effort: high,"
               " permissions: readonly, profile: explore}\n")
    args = argparse.Namespace(workspace=str(ws), runtime=None, model=None, reasoning_effort=None,
                              permission_mode="yolo", agent="build", json=True, role=None)
    resolved = gy.load_effective(ws)

    plan = _apply_role(args, resolved, prepare_runtime_catalog(str(ws)))

    assert (args.runtime, args.model, args.reasoning_effort, args.agent) == (
        "native", "ollama/llama3", "high", "explore")
    assert args.permission_mode == "readonly"  # the stricter of flag and role
    record = plan.record()
    assert record["digest"] and record["provenance"]["roles.local"] == "user-config"
    assert record["provenance"]["defaults.role"] == "user-config"


def test_a_model_outside_allowed_models_and_an_unknown_harness_refuse(tmp_path):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime.registry import RegistryError

    ws = _repo(tmp_path / "ws")
    catalog = prepare_runtime_catalog(str(ws))
    resolved = gy.resolve(gy.parse({"version": 1, "roles": {"r": {"harness": "nope"}}}), None,
                          cli_role="r")
    with pytest.raises(RegistryError):
        roles.plan_role(resolved, catalog)


def test_static_role_planning_executes_nothing_and_preserves_store_bytes(tmp_path, monkeypatch):
    import socket
    import subprocess

    from garuda.agents import setup
    from garuda.flows import packaged

    ws = tmp_path / "ws"
    (ws / ".agent").mkdir(parents=True)
    (ws / ".agent" / "settings.yaml").write_text(
        "runtime_refs: [{alias: checker, runtime_id: external}]\n")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "external", "kind": "acp", "version": "1",
        "command": [sys.executable], "version_args": [sys.executable, "--version"],
        "auth_probe": {"argv": [sys.executable, "--version"]},
    }]}))
    _user_file("version: 1\nroles:\n"
               "  reviewer: {harness: checker, model_id: exact/model}\n")
    roots = [ws, settings.parent, Path(os.environ["GARUDA_SESSIONS_DIR"]),
             Path(os.environ["GARUDA_LEASES_DIR"])]

    def snapshot():
        return {p: p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}

    def forbidden(*args, **kwargs):
        raise AssertionError("static role planning tried execution or a network/model call")

    before = snapshot()
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(setup.RuntimeCatalog, "discover", forbidden)
    monkeypatch.setattr("garuda.model.factory.ModelFactory.build", forbidden)
    monkeypatch.setattr("garuda.model.factory.ModelFactory.build_spec", forbidden)
    monkeypatch.setattr("garuda.agents.fallbacks.choose", forbidden)

    resolved = gy.load_effective(ws, cli_role="reviewer")
    plan = roles.plan_role(resolved, setup.prepare_runtime_catalog(ws))
    assert (plan.runtime_id, plan.model_id) == ("external", "exact/model")
    assert packaged.missing_roles(packaged.available(resolved)["pair"][0], resolved) == ["coder"]
    assert snapshot() == before


# --- ACP ------------------------------------------------------------------------------


@pytest.fixture
def fake_acp(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "fake-acp-shim"
    shim.write_text(f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(REPO))} exec "
                    f"{shlex.quote(sys.executable)} -m garuda.acp.fake_agent "
                    '--profile config-options --agent-info \'{"version": "1"}\' "$@"\n')
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = tmp_path / "settings.yaml"
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    settings.write_text("runtimes:\n  - runtime_id: fakecfg\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n")
    return _repo(tmp_path / "ws")


def _prove(monkeypatch, version="1"):
    monkeypatch.setitem(roles.PROVEN_OPTIONS, ("fakecfg", version),
                        {"model_id": "model", "effort": "effort"})


def _run(monkeypatch, capsys, ws, *extra):
    from tests.test_runtime_cli import _main

    return _main(monkeypatch, capsys, "run", "-t", "hello", "--workspace", str(ws), *extra)


ROLE = "version: 1\nroles:\n  coder: {{harness: fakecfg, model_id: {model}, effort: high}}\n"


def test_a_proven_adapter_gets_the_exact_options_before_the_prompt(fake_acp, monkeypatch, capsys):
    _prove(monkeypatch)
    _user_file(ROLE.format(model="fake-large"))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--workspace-kind", "local")

    assert code == 0, out
    assert "done: hello (model=fake-large, effort=high)" in out
    (meta,) = SessionStore().list_sessions()
    role = meta["role"]
    assert role["acp_options"] == {"model": "fake-large", "effort": "high"}
    assert role["adapter"]["runtime_id"] == "fakecfg" and role["model_id"] == "fake-large"


@pytest.mark.parametrize("workspace_kind, extra", [
    ("docker", ("--role", "coder", "--no-network")),
    ("docker", ("--allow-network",)),
    ("docker", ("--bg",)),
    ("remote", ()),
    ("sandbox", ()),
    ("tmux", ()),
])
def test_acp_roles_refuse_nonlocal_workspaces(fake_acp, monkeypatch, capsys, workspace_kind, extra):
    _prove(monkeypatch)
    _user_file(ROLE.format(model="fake-large") + "defaults: {role: coder}\n")
    acp = AsyncMock(return_value=0)
    native = AsyncMock(side_effect=AssertionError("native model setup was reached"))
    worker = Mock(side_effect=AssertionError("background worker was reached"))
    monkeypatch.setattr("garuda.interfaces.main.run_acp_command", acp)
    monkeypatch.setattr("garuda.agents.setup.prepare_agent_run", native)
    monkeypatch.setattr("garuda.interfaces.bg_sessions._spawn_worker", worker)

    code, out = _run(monkeypatch, capsys, fake_acp, "--workspace-kind", workspace_kind, *extra)

    assert code == 2, out
    assert out.splitlines() == [
        "Error: role.workspace_unsupported: role coder runs on fakecfg, "
        f"which cannot run in a {workspace_kind} workspace",
    ]
    acp.assert_not_called()
    native.assert_not_called()
    worker.assert_not_called()
    assert SessionStore().list_sessions() == []


@pytest.mark.parametrize("workspace_kind, extra", [
    ("docker", ()),
    ("docker", ("--bg",)),
    ("sandbox", ()),
    ("tmux", ()),
])
def test_a_named_acp_runtime_refuses_nonlocal_workspaces_like_a_role(
        fake_acp, monkeypatch, capsys, workspace_kind, extra):
    """`--runtime <acp>` used to drop `--workspace-kind docker` and run on the host."""
    acp = AsyncMock(return_value=0)
    native = AsyncMock(side_effect=AssertionError("native model setup was reached"))
    worker = Mock(side_effect=AssertionError("background worker was reached"))
    monkeypatch.setattr("garuda.interfaces.main.run_acp_command", acp)
    monkeypatch.setattr("garuda.agents.setup.prepare_agent_run", native)
    monkeypatch.setattr("garuda.interfaces.bg_sessions._spawn_worker", worker)

    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "fakecfg",
                     "--workspace-kind", workspace_kind, *extra)

    assert code == 2, out
    assert out.splitlines() == [
        "Error: role.workspace_unsupported: runtime fakecfg is an external harness, "
        f"which cannot run in a {workspace_kind} workspace",
    ]
    acp.assert_not_called()
    native.assert_not_called()
    worker.assert_not_called()
    assert SessionStore().list_sessions() == []


def _start_as(fake_acp, tmp_path, monkeypatch, profile):
    """Run the fakecfg harness as a real fake ACP agent with `profile`."""
    shim = tmp_path / "bin" / f"fake-acp-{profile}"
    shim.write_text(f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(REPO))} exec "
                    f"{shlex.quote(sys.executable)} -m garuda.acp.fake_agent --profile {profile} "
                    "--agent-info '{\"version\": \"1\"}' \"$@\"\n")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    settings = tmp_path / "settings.yaml"
    settings.write_text(settings.read_text().replace("fake-acp-shim", f"fake-acp-{profile}"))


START_CHAINS = ["", ", fallback: [{harness: native, model_id: fixture/model}]"]


def _start_refusal(fake_acp, tmp_path, monkeypatch, capsys, fallback, profile):
    """A role whose harness fails to start refuses with that cause; native never runs."""
    _prove(monkeypatch)
    _user_file("version: 1\nroles:\n"
               f"  coder: {{harness: fakecfg, model_id: fake-large{fallback}}}\n")
    _start_as(fake_acp, tmp_path, monkeypatch, profile)
    native = AsyncMock(side_effect=AssertionError("native model setup was reached"))
    monkeypatch.setattr("garuda.agents.setup.prepare_agent_run", native)

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--workspace-kind", "local")

    assert code == 1, out
    banner, error = out.splitlines()
    assert banner == "[garuda] role coder: fakecfg (fake-large)"
    assert error.startswith("Error: role.start_failed: role coder could not start on fakecfg: ")
    native.assert_not_called()
    (meta,) = SessionStore().list_sessions()
    assert meta["status"] == "failed"
    assert [segment["runtime_id"] for segment in meta["runtime_segments"]] == ["fakecfg"]
    return error


@pytest.mark.parametrize("fallback", START_CHAINS)
def test_a_logged_out_acp_role_refuses_with_the_start_error(
        fake_acp, tmp_path, monkeypatch, capsys, fallback):
    error = _start_refusal(fake_acp, tmp_path, monkeypatch, capsys, fallback, "logged-out")
    assert "login required" in error


@pytest.mark.parametrize("fallback", START_CHAINS)
def test_a_slow_start_acp_role_refuses_with_the_deadline(
        fake_acp, tmp_path, monkeypatch, capsys, fallback):
    monkeypatch.setattr("garuda.acp.client.HANDSHAKE_TIMEOUT", 0.5)
    error = _start_refusal(fake_acp, tmp_path, monkeypatch, capsys, fallback, "slow-initialize")
    # The message names the deadline and how to raise it (#687).
    assert error.endswith("role coder could not start on fakecfg: initialize exceeded its 0.5s "
                          f"deadline; raise harnesses.fakecfg.handshake_timeout_sec in {gy.user_path()}")


@pytest.mark.parametrize("configured, code", [("", 1), (", handshake_timeout_sec: 30", 0)])
def test_a_slow_starting_harness_starts_within_its_configured_deadline(
        fake_acp, tmp_path, monkeypatch, capsys, configured, code):
    """#687: `harnesses.<id>.handshake_timeout_sec` raises the ACP startup deadline."""
    _prove(monkeypatch)
    monkeypatch.setattr("garuda.acp.client.HANDSHAKE_TIMEOUT", 0.5)  # the default, shortened
    shim = tmp_path / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace("#!/bin/sh\n", "#!/bin/sh\nsleep 2\n", 1))
    _user_file(ROLE.format(model="fake-large")
               + f"harnesses: {{fakecfg: {{max_parallel: 1{configured}}}}}\n")

    exit_code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder",
                          "--workspace-kind", "local")

    assert exit_code == code, out
    if code:
        assert "initialize exceeded its 0.5s deadline" in out
    else:
        assert "done: hello (model=fake-large, effort=high)" in out


def test_a_model_the_agent_does_not_offer_refuses_before_the_prompt(fake_acp, monkeypatch, capsys):
    _prove(monkeypatch)
    _user_file(ROLE.format(model="fake-huge"))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and ("role.model_unavailable: fakecfg does not offer model 'fake-huge' "
                          "this session (offered: fake-small, fake-large, fake-mini)") in out
    assert "done:" not in out  # nothing was prompted
    (meta,) = SessionStore().list_sessions()
    assert meta["status"] == "failed"


def test_an_adapter_reporting_another_version_refuses_before_the_prompt(
        fake_acp, monkeypatch, capsys):
    _prove(monkeypatch)
    shim = fake_acp.parent / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace('"version": "1"', '"version": "2"'))
    _user_file(ROLE.format(model="fake-large"))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "role.adapter_mismatch" in out
    assert "done:" not in out  # nothing was prompted


def test_an_unproven_adapter_refuses_before_launch(fake_acp, monkeypatch, capsys):
    _user_file(ROLE.format(model="fake-large"))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "role.options_unproven" in out
    assert SessionStore().list_sessions() == []


def test_a_role_without_options_needs_no_proof(fake_acp, monkeypatch, capsys):
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")
    assert code == 0 and "done: hello (model=fake-small, effort=medium)" in out


FAKE_MODES = {"ask": "readonly", "edit": "smart", "everything": "yolo"}


def _modes(monkeypatch, defaults=None):
    monkeypatch.setitem(roles.PROVEN_OPTIONS, ("fakecfg", "1"),
                        {"model_id": "model", "effort": "effort", "harness_mode": "mode"})
    monkeypatch.setitem(roles.MODE_AUTHORITY, "fakecfg", FAKE_MODES)
    if defaults is not None:
        monkeypatch.setitem(roles.DEFAULT_MODES, "fakecfg", defaults)


def test_a_role_runs_in_the_harness_mode_it_names(fake_acp, monkeypatch, capsys):
    _modes(monkeypatch)
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, harness_mode: edit}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["role"]["acp_options"] == {"mode": "edit"}
    assert meta["role"]["harness_mode"] == "edit"


def test_a_proven_adapter_gets_the_default_mode_for_what_the_run_may_do(
        fake_acp, fake_acp_confinement, monkeypatch, capsys):
    _modes(monkeypatch, {"readonly": "ask", "smart": "edit"})
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    fake_acp_confinement("fakecfg")

    assert _run(monkeypatch, capsys, fake_acp, "--role", "coder")[0] == 0
    assert _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--no-edits")[0] == 0

    modes = sorted(m["role"]["acp_options"]["mode"] for m in SessionStore().list_sessions())
    assert modes == ["ask", "edit"]


def test_a_cli_harness_mode_overrides_the_role_for_one_run(fake_acp, monkeypatch, capsys):
    _modes(monkeypatch)
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, harness_mode: edit}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--harness-mode", "ask")

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["role"]["acp_options"] == {"mode": "ask"}


@pytest.mark.parametrize("config, extra, code", [
    ("{harness: fakecfg, harness_mode: everything}", (), "role.mode_exceeds_permissions"),
    ("{harness: fakecfg, harness_mode: edit, write_policy: no-edits}", (),
     "role.mode_exceeds_permissions"),
    ("{harness: fakecfg, harness_mode: edit}", ("--no-edits",), "role.mode_exceeds_permissions"),
    ("{harness: fakecfg, harness_mode: sideways}", (), "role.mode_unknown"),
])
def test_a_mode_beyond_the_role_refuses_before_launch(fake_acp, monkeypatch, capsys,
                                                      config, extra, code, fake_acp_confinement):
    _modes(monkeypatch)
    _user_file(f"version: 1\nroles: {{coder: {config}}}\n")
    fake_acp_confinement("fakecfg")

    status, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", *extra)

    assert status in (1, 2) and code in out, out
    assert SessionStore().list_sessions() == []


def test_a_yolo_role_may_name_a_bypassing_mode_that_is_never_a_default(monkeypatch):
    for runtime in ("claude", "codex"):
        bypass = next(m for m, level in roles.MODE_AUTHORITY[runtime].items() if level == "yolo")
        assert bypass not in roles.DEFAULT_MODES[runtime].values()
        plan = roles.RolePlan(role="r", runtime_id=runtime, kind="acp", permissions="yolo",
                              harness_mode=bypass)
        assert roles.harness_mode(plan) == bypass


@pytest.mark.parametrize("runtime, permissions, no_edits, expected", [
    ("claude", "smart", False, "acceptEdits"), ("claude", None, True, "default"),
    ("claude", "auto", False, "auto"), ("codex", "smart", False, "workspace-write"),
    ("codex", "smart", True, "read-only"), ("codex", "auto", False, "agent"),
    ("codex", "yolo", False, "agent"),
    ("native", "smart", False, None),
])
def test_default_modes(runtime, permissions, no_edits, expected):
    plan = roles.RolePlan(role="r", runtime_id=runtime, kind="acp", permissions=permissions)
    assert roles.harness_mode(plan, no_edits=no_edits) == expected


@pytest.mark.parametrize("selection, permission", [
    (["--role", "coder"], ["--permission-mode", "readonly"]),
    (["--runtime", "fakecfg"], ["--mode", "readonly", "--permission-mode", "yolo"]),
])
def test_a_stricter_run_ceiling_picks_the_mode(
        fake_acp, fake_acp_confinement, monkeypatch, capsys, selection, permission):
    _modes(monkeypatch, {"readonly": "ask", "smart": "edit"})
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    fake_acp_confinement("fakecfg")

    code, out = _run(monkeypatch, capsys, fake_acp, *selection, *permission)

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["confinement"]["source"] == "read-only"
    assert meta.get("role", meta)["acp_options"] == {"mode": "ask"}


def test_codex_auto_review_needs_the_auto_ceiling():
    smart = roles.RolePlan(role="r", runtime_id="codex", kind="acp", permissions="smart",
                           harness_mode="agent")
    with pytest.raises(RoleRefused) as caught:
        roles.harness_mode(smart)
    assert caught.value.code == "role.mode_exceeds_permissions"
    auto = roles.RolePlan(role="r", runtime_id="codex", kind="acp", permissions="auto",
                          harness_mode="agent")
    assert roles.harness_mode(auto) == "agent"
    with pytest.raises(RoleRefused):
        roles.harness_mode(auto, ceiling="smart")


def test_an_unproven_adapter_keeps_its_own_mode_unless_one_is_named():
    plan = roles.RolePlan(role="r", runtime_id="claude", kind="acp")
    assert roles.acp_options(plan, "0.1.0") == {}
    with pytest.raises(RoleRefused) as caught:
        roles.acp_options(roles.RolePlan(role="r", runtime_id="claude", kind="acp",
                                         harness_mode="acceptEdits"), "0.1.0")
    assert caught.value.code == "role.options_unproven"
    assert roles.acp_options(plan, "0.85.0") == {"mode": "acceptEdits"}


@pytest.mark.parametrize("version, model", [("2.1.1", "gpt-6.1-sol"), ("2.9.0", "gpt-6.2-sol")])
def test_codex_adapter_accepts_the_role_options_it_offers(version, model):
    capture = REPO / "tests" / "fixtures" / "acp" / "codex" / f"codex-{version}.json"
    offered = json.loads(capture.read_text())["session_new"]["configOptions"]
    plan = roles.RolePlan(role="coder", runtime_id="codex", kind="acp", model_id=model,
                          effort="high", harness_mode="workspace-write")

    options = roles.acp_options(plan, version)

    assert options == {"model": model, "reasoning_effort": "high", "mode": "workspace-write"}
    roles.check_offered(options, offered)
    with pytest.raises(RoleRefused) as caught:
        roles.acp_options(plan, "2.9.0-unproven")
    assert caught.value.code == "role.options_unproven"


def test_claude_adapter_0_110_1_accepts_haiku_with_effort_and_auto():
    """#695: the current Claude adapter offers Haiku 5.5 with effort and `auto`."""
    capture = REPO / "tests" / "fixtures" / "acp" / "claude" / "claude-0.110.1.json"
    offered = json.loads(capture.read_text())["session_new"]["configOptions"]
    plan = roles.RolePlan(role="h-coder", runtime_id="claude", kind="acp", model_id="haiku",
                          effort="high", permissions="auto")

    options = roles.acp_options(plan, "0.110.1")

    assert options == {"model": "haiku", "effort": "high", "mode": "auto"}
    roles.check_offered(options, offered, model="haiku", runtime_id="claude")
    models = next(o for o in offered if o["id"] == "model")["options"]
    assert next(o["name"] for o in models if o["value"] == "haiku") == "Haiku 5.5"
    # A smart role gets acceptEdits set, not the adapter's own default of auto.
    smart = roles.RolePlan(role="r", runtime_id="claude", kind="acp", permissions="smart")
    assert roles.acp_options(smart, "0.110.1") == {"mode": "acceptEdits"}
    with pytest.raises(RoleRefused) as caught:
        roles.acp_options(plan, "0.110.2")
    assert caught.value.code == "role.options_unproven"


def test_a_known_readonly_mode_cannot_fall_back_to_an_unproven_adapter_default():
    plan = roles.RolePlan(role="r", runtime_id="codex", kind="acp")
    with pytest.raises(RoleRefused, match="role.options_unproven"):
        roles.acp_options(plan, "unknown", ceiling="readonly")
    assert roles.acp_options(plan, "2.1.1", ceiling="readonly") == {"mode": "read-only"}


def test_check_offered():
    offered = [{"id": "model", "options": [{"value": "a"}]}]
    roles.check_offered({"model": "a"}, offered)
    with pytest.raises(RoleRefused) as caught:
        roles.check_offered({"model": "b"}, offered)
    assert caught.value.code == "role.model_unavailable"
    with pytest.raises(RoleRefused) as caught:
        roles.check_offered({"effort": "high"}, offered)
    assert caught.value.code == "role.option_missing"


def test_a_model_the_agent_no_longer_offers_is_the_reported_cause():
    """#694: the session inherits a retired model that offers no effort; say so."""
    offered = [{"id": "model", "currentValue": "gpt-6.2-sol",
                "options": [{"value": v} for v in ("gpt-6-luna", "gpt-5.6-terra")]}]
    with pytest.raises(RoleRefused) as caught:
        roles.check_offered({"reasoning_effort": "high", "model": "gpt-6.2-sol"}, offered,
                            runtime_id="codex")
    assert str(caught.value) == ("role.model_unavailable: codex does not offer model "
                                 "'gpt-6.2-sol' this session (offered: gpt-6-luna, gpt-5.6-terra)")
    with pytest.raises(RoleRefused) as caught:
        roles.check_offered({"reasoning_effort": "high"}, offered, model="gpt-6-luna")
    assert str(caught.value) == ("role.option_missing: the agent offers no 'reasoning_effort' "
                                 "option for model 'gpt-6-luna' this session")


def test_a_mode_the_model_does_not_take_names_the_model_and_the_permissions_that_fit():
    """#694: Haiku on claude-agent-acp 0.85.0 takes `auto` as `acceptEdits`."""
    refusal = roles.not_applied("claude", "mode", "auto", "acceptEdits", model="haiku")
    assert refusal.code == "role.option_not_applied"
    assert str(refusal) == (
        "role.option_not_applied: the agent reports mode='acceptEdits' after setting 'auto': "
        "model 'haiku' does not support mode 'auto' on claude; use permissions: smart "
        "(mode acceptEdits) or another model")
    offered = [{"id": "mode", "options": [{"value": v} for v in
                                          ("default", "acceptEdits", "bypassPermissions")]}]
    with pytest.raises(RoleRefused) as caught:
        roles.check_offered({"mode": "auto"}, offered, model="haiku", runtime_id="claude")
    assert caught.value.code == "role.option_unavailable"
    assert "for model 'haiku'" in str(caught.value)
    assert str(caught.value).endswith("use permissions: smart (mode acceptEdits) or another model")


def test_reported_mode_prefers_the_mode_option_over_the_session_modes():
    options = [{"id": "mode", "currentValue": "acceptEdits"}]
    assert roles.reported_mode(options, {"currentModeId": "auto"}) == "acceptEdits"
    assert roles.reported_mode([], {"currentModeId": "auto"}) == "auto"
    assert roles.reported_mode([{"id": "model", "currentValue": "x"}], None) is None
    assert roles.reported_mode([{"id": "mode", "currentValue": None}], {"currentModeId": "auto"}) is None


@pytest.mark.parametrize("required, reported, permission, version, refused", [
    # An unproven claude-agent-acp (0.110.1 before #695) starts in `auto`: a smart run
    # must not act in it (#700).
    ("smart", "auto", "smart", "0.120.0", "cannot set the mode on this adapter version"),
    ("smart", "bypassPermissions", "smart", "0.120.0", "needs permissions: yolo"),
    ("readonly", "acceptEdits", "readonly", "0.85.0", "needs permissions: smart"),
    ("smart", None, "smart", "0.120.0", "reports no permission mode"),
    ("smart", "sideways", "smart", "0.120.0", "which Garuda does not know"),
    # A yolo run with no named mode requires Claude's `auto`: never a bypass default.
    ("auto", "bypassPermissions", "yolo", "0.120.0", "needs permissions: yolo"),
    ("auto", "sideways", "yolo", "0.120.0", "which Garuda does not know"),
    # An explicit auto role on an unproven adapter runs when the agent reports auto.
    ("auto", "auto", "auto", "0.120.0", None),
    ("smart", "default", "smart", "0.120.0", None),
    ("smart", "acceptEdits", "smart", "0.120.0", None),
])
def test_check_mode(required, reported, permission, version, refused):
    def check():
        return roles.check_mode("claude", required, reported, adapter_version=version,
                                permission=permission, set_by_garuda=False)

    if refused is None:
        assert check() == {"mode": reported, "authority": roles.MODE_AUTHORITY["claude"][reported],
                           "required": required, "source": "agent"}
        return
    with pytest.raises(RoleRefused) as caught:
        check()
    assert caught.value.code == "role.mode_unenforced"
    assert refused in str(caught.value)


@pytest.fixture
def production_tables(monkeypatch):
    """Garuda's own mode tables only: the fake agent does not stand in for unknown ids."""
    monkeypatch.setattr(roles, "MODE_AUTHORITY", dict(roles.MODE_AUTHORITY))


def _check(runtime, required, reported, **kwargs):
    return roles.check_mode(runtime, required, reported, adapter_version="9.9.9",
                            permission=required, set_by_garuda=False, **kwargs)


@pytest.mark.parametrize("runtime", ["goose", "cursor", "omp", "pi", "claude-next"])
@pytest.mark.parametrize("required", ["readonly", "smart", "auto"])
@pytest.mark.parametrize("reported", ["default", "build", None])
def test_a_harness_garuda_cannot_classify_refuses_below_yolo(runtime, required, reported, production_tables):
    """#732: no mode table means no proof the run stays within its permissions."""
    with pytest.raises(RoleRefused) as caught:
        _check(runtime, required, reported)
    assert caught.value.code == "role.mode_unenforced"
    message = str(caught.value)
    assert f"this run allows permissions: {required} at most" in message
    if reported is None:
        assert "reports no permission mode" in message
    else:
        assert f"Garuda does not know what {runtime}'s modes allow" in message
        assert f"only permissions: yolo runs {runtime} in it" in message


@pytest.mark.parametrize("runtime", ["goose", "claude-next", "opencode", "claude"])
@pytest.mark.parametrize("reported", ["anything", None])
def test_a_yolo_run_accepts_a_mode_garuda_cannot_classify(runtime, reported, production_tables):
    """The top of the scale: no mode can do more than the run explicitly allows."""
    assert _check(runtime, "yolo", reported) == {
        "mode": reported, "authority": None, "required": "yolo", "source": "agent"}


@pytest.mark.parametrize("required, reported, refused", [
    ("readonly", "build", "runs in mode 'build', which needs permissions: auto"),
    ("smart", "build", "runs in mode 'build', which needs permissions: auto"),
    ("smart", "plan", "runs in mode 'plan', which needs permissions: auto"),
    ("auto", "review", "runs in mode 'review', which Garuda does not know"),
    ("auto", "build", None),
    ("auto", "plan", None),
    ("yolo", "build", None),
])
def test_opencode_modes_are_classified(required, reported, refused):
    """OpenCode 2.3.2 starts in `build`, which runs tools by the user's own rules."""
    if refused is None:
        assert _check("opencode", required, reported)["authority"] == "auto"
        return
    with pytest.raises(RoleRefused) as caught:
        _check("opencode", required, reported)
    assert caught.value.code == "role.mode_unenforced" and refused in str(caught.value)
    if "needs permissions" in refused:
        assert "Garuda cannot set a mode on opencode" in str(caught.value)


@pytest.mark.parametrize("runtime, reported, enforced", [
    ("goose", "default", True),      # no table: the read-only mount stops writes
    ("opencode", "build", True),     # no mode of opencode's is readonly
    ("claude", "auto", False),       # claude has readonly modes, so it must use one
    ("claude", "plan", None),        # and does
])
def test_a_confined_readonly_run_relies_on_its_mount_only_without_a_readonly_mode(
        runtime, reported, enforced, production_tables):
    if enforced is False:
        with pytest.raises(RoleRefused):
            _check(runtime, "readonly", reported, confined=True)
        return
    record = _check(runtime, "readonly", reported, confined=True)
    assert record.get("enforced_by") == ("confinement" if enforced else None)
    with pytest.raises(RoleRefused):  # unconfined, the same mode refuses
        _check(runtime, "readonly", "build" if runtime != "claude" else "auto")


@pytest.mark.parametrize("permissions, harness_mode, no_edits, expected", [
    ("smart", None, False, "smart"), ("auto", None, False, "auto"),
    ("yolo", None, False, "yolo"), ("auto", None, True, "readonly"),
])
def test_every_acp_run_has_a_required_authority(permissions, harness_mode, no_edits, expected,
                                                production_tables):
    for runtime in ("goose", "opencode", "claude-next"):
        plan = roles.RolePlan(role="r", runtime_id=runtime, kind="acp", permissions=permissions)
        assert roles.required_authority(plan, no_edits=no_edits) == expected


def test_an_explicit_run_permission_sets_a_role_less_run_and_only_lowers_a_role():
    """#661 B1: ``--permission-mode`` is the run's own permission without a role."""
    role = roles.RolePlan(role="r", runtime_id="opencode", kind="acp", permissions="smart")
    assert roles.acp_permission(None, requested="auto", ceiling="auto") == "auto"
    assert roles.acp_permission(None, requested="yolo", ceiling="yolo") == "yolo"
    assert roles.acp_permission(None) == "smart"
    assert roles.acp_permission(None, requested="yolo", ceiling="smart") == "smart"
    assert roles.acp_permission(role, requested="auto", ceiling="auto") == "smart"
    assert roles.acp_permission(None, requested="auto", no_edits=True) == "readonly"


def test_the_required_authority_follows_the_mode_garuda_selects():
    def plan(runtime, permissions, mode=None):
        return roles.RolePlan(role="r", runtime_id=runtime, kind="acp",
                              permissions=permissions, harness_mode=mode)

    # Garuda never selects a bypass mode, so a yolo run with no mode requires auto.
    assert roles.required_authority(plan("claude", "yolo")) == "auto"
    assert roles.required_authority(plan("claude", "yolo", "bypassPermissions")) == "yolo"
    assert roles.required_authority(plan("codex", "smart")) == "smart"
    assert roles.required_authority(plan("claude", "auto", "acceptEdits")) == "smart"


AUTO_MODES = {**FAKE_MODES, "judge": "auto"}


def _mode_shim(fake_acp, initial: str | None, profile: str = "config-options") -> None:
    """The fake harness starts in `initial` (``None``: reports no mode)."""
    shim = fake_acp.parent / "bin" / "fake-acp-shim"
    text = shim.read_text().replace("--profile config-options", f"--profile {profile}")
    text = text.replace('"$@"', f'--initial-mode {initial or "none"} "$@"')
    shim.write_text(text)


def _known_modes(monkeypatch, *, proven: bool):
    monkeypatch.setitem(roles.MODE_AUTHORITY, "fakecfg", AUTO_MODES)
    monkeypatch.setitem(roles.DEFAULT_MODES, "fakecfg", {
        "readonly": "ask", "smart": "edit", "auto": "judge", "yolo": "judge"})
    if proven:
        monkeypatch.setitem(roles.PROVEN_OPTIONS, ("fakecfg", "1"),
                            {"model_id": "model", "effort": "effort", "harness_mode": "mode"})


SELECTIONS = {
    "role": ("version: 1\nroles: {coder: {harness: fakecfg, permissions: smart}}\n",
             ("--role", "coder")),
    "defaults.role": ("version: 1\nroles: {coder: {harness: fakecfg}}\n"
                      "defaults: {role: coder}\n", ()),
    "runtime": ("version: 1\n", ("--runtime", "fakecfg")),
}


@pytest.mark.parametrize("selection", sorted(SELECTIONS))
@pytest.mark.parametrize("initial", ["judge", "everything"])
def test_an_unproven_adapter_broader_than_the_run_refuses_before_the_prompt(
        fake_acp, monkeypatch, capsys, selection, initial):
    """#700: the adapter's own default is broader than smart, and Garuda cannot set one."""
    _known_modes(monkeypatch, proven=False)
    _mode_shim(fake_acp, initial)
    config, extra = SELECTIONS[selection]
    _user_file(config)

    code, out = _run(monkeypatch, capsys, fake_acp, *extra)

    assert code == 1, out
    assert f"role.mode_unenforced: fakecfg 1 runs in mode {initial!r}" in out
    assert "Garuda cannot set a mode on fakecfg, so this harness needs permissions: " in out
    assert "done:" not in out  # nothing was prompted
    (meta,) = SessionStore().list_sessions()
    assert meta["status"] == "failed" and "acp_mode" not in meta


@pytest.mark.parametrize("selection", sorted(SELECTIONS))
def test_a_proven_adapter_sets_the_run_mode_over_a_broader_default(
        fake_acp, monkeypatch, capsys, selection):
    _known_modes(monkeypatch, proven=True)
    _mode_shim(fake_acp, "everything")
    config, extra = SELECTIONS[selection]
    _user_file(config)

    code, out = _run(monkeypatch, capsys, fake_acp, *extra)

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    mode = {"mode": "edit", "authority": "smart", "required": "smart", "source": "garuda"}
    assert meta["acp_mode"] == mode
    if selection != "runtime":
        assert meta["role"]["effective_mode"] == mode
        assert meta["role"]["acp_options"] == {"mode": "edit"}
    else:
        assert meta["acp_options"] == {"mode": "edit"}


@pytest.mark.parametrize("permissions, initial, refused", [
    ("auto", "judge", False),       # the live campaign's explicit auto roles keep running
    ("auto", "edit", False),        # a narrower default is fine
    ("auto", "everything", True),   # never broader than auto without a proven set
    ("yolo", "everything", True),   # an unproven yolo role never bypasses approval
    ("smart", "ask", False),
])
def test_an_unproven_adapter_runs_only_in_a_mode_it_reports_within_the_role(
        fake_acp, monkeypatch, capsys, permissions, initial, refused):
    _known_modes(monkeypatch, proven=False)
    _mode_shim(fake_acp, initial)
    _user_file(f"version: 1\nroles: {{coder: {{harness: fakecfg, permissions: {permissions}}}}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    (meta,) = SessionStore().list_sessions()
    if refused:
        assert code == 1 and "role.mode_unenforced" in out and "done:" not in out
        return
    assert code == 0, out
    assert meta["acp_mode"]["mode"] == initial and meta["acp_mode"]["source"] == "agent"
    assert meta["role"]["effective_mode"] == meta["acp_mode"]


def test_an_agent_that_reports_no_mode_refuses_before_the_prompt(fake_acp, monkeypatch, capsys):
    _known_modes(monkeypatch, proven=False)
    _mode_shim(fake_acp, None, profile="success")
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "role.mode_unenforced: fakecfg 1 reports no permission mode" in out
    assert "done:" not in out


def _as_runtime(runtime_id: str, modes: str = "") -> None:
    """Also register the fake shim as ``runtime_id``: a trusted global ``runtimes:``
    entry, which replaces a shipped manifest of the same id."""
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + f"  - runtime_id: {runtime_id}\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n"
                        + (f"    modes: {modes}\n" if modes else ""))


@pytest.mark.parametrize("initial, refused", [("edit", False), ("judge", True), ("odd", True)])
def test_a_trusted_runtimes_entry_may_classify_its_own_modes(
        fake_acp, monkeypatch, capsys, production_tables, initial, refused):
    """A renamed adapter Garuda has no table for: the user who trusted its command
    classifies its modes in the same entry, and the session records that."""
    _as_runtime("claude-next", "{ask: readonly, edit: smart, judge: auto}")
    _mode_shim(fake_acp, initial)

    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "claude-next")

    if refused:
        assert code == 1 and "role.mode_unenforced: claude-next 1" in out and "done:" not in out
        return
    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["acp_mode"] == {"mode": "edit", "authority": "smart", "required": "smart",
                                "source": "agent", "classified_by": "runtimes"}


def test_a_runtimes_entry_cannot_reclassify_a_harness_garuda_knows(fake_acp, monkeypatch, capsys):
    _as_runtime("opencode", "{build: readonly}")
    _mode_shim(fake_acp, "build")

    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "opencode")

    assert code == 1 and "opencode 1 runs in mode 'build', which needs permissions: auto" in out


@pytest.mark.parametrize("modes", [{"build": "everything"}, {}, ["build"], {"": "smart"}])
def test_runtimes_modes_must_map_modes_to_permissions(modes):
    from garuda.runtime.registry import RegistryError, parse_global_manifests

    with pytest.raises(RegistryError, match="modes"):
        parse_global_manifests([{"runtime_id": "x", "kind": "acp", "command": ["x"],
                                 "modes": modes}])


def test_a_harness_garuda_cannot_classify_refuses_a_smart_run_before_the_prompt(
        fake_acp, monkeypatch, capsys, production_tables):
    """#732: a runtime id with no mode table (another harness, a renamed adapter)."""
    _mode_shim(fake_acp, "ask")

    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "fakecfg")

    assert code == 1, out
    assert ("role.mode_unenforced: fakecfg 1 runs in mode 'ask', and Garuda does not know "
            "what fakecfg's modes allow") in out
    assert "done:" not in out  # nothing was prompted
    (meta,) = SessionStore().list_sessions()
    assert meta["status"] == "failed" and "acp_mode" not in meta


@pytest.mark.parametrize("permissions", ["smart", "auto", "yolo"])
def test_an_explicit_role_on_a_harness_garuda_cannot_classify(
        fake_acp, monkeypatch, capsys, production_tables, permissions):
    """Only `permissions: yolo`, the top of the scale, accepts a mode Garuda cannot
    classify: an unknown mode may approve everything, which is more than auto."""
    _mode_shim(fake_acp, "everything")
    _user_file(f"version: 1\nroles: {{coder: {{harness: fakecfg, permissions: {permissions}}}}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    (meta,) = SessionStore().list_sessions()
    if permissions != "yolo":
        assert code == 1 and "done:" not in out, out
        assert "role.mode_unenforced: fakecfg 1 runs in mode 'everything'" in out
        assert "only permissions: yolo runs fakecfg in it" in out
        return
    assert code == 0, out
    mode = {"mode": "everything", "authority": None, "required": "yolo", "source": "agent"}
    assert meta["acp_mode"] == mode and meta["role"]["effective_mode"] == mode


@pytest.mark.parametrize("permissions", ["smart", "auto"])
def test_a_mode_garuda_does_not_know_refuses_before_the_prompt(
        fake_acp, monkeypatch, capsys, permissions):
    _known_modes(monkeypatch, proven=False)
    _mode_shim(fake_acp, "sideways")
    _user_file(f"version: 1\nroles: {{coder: {{harness: fakecfg, permissions: {permissions}}}}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "done:" not in out, out
    assert "fakecfg 1 runs in mode 'sideways', which Garuda does not know" in out


@pytest.mark.parametrize("config, extra, refused", [
    # The live campaign's OpenCode coder.
    ("roles: {oc-coder: {harness: opencode, permissions: auto}}\n", ("--role", "oc-coder"),
     False),
    ("roles: {oc-coder: {harness: opencode, permissions: yolo}}\n", ("--role", "oc-coder"),
     False),
    ("roles: {oc-coder: {harness: opencode, permissions: smart}}\n", ("--role", "oc-coder"),
     True),
    ("", ("--runtime", "opencode"), True),
    # #661 B1: an explicit --permission-mode sets a role-less run's permission
    # (the documented way to run OpenCode)...
    ("", ("--runtime", "opencode", "--permission-mode", "auto"), False),
    ("", ("--runtime", "opencode", "--permission-mode", "yolo"), False),
    ("", ("--runtime", "opencode", "--permission-mode", "smart"), True),
    # ...but a role stays the authority: the flag never raises it, only lowers it.
    ("roles: {oc-coder: {harness: opencode, permissions: smart}}\n",
     ("--role", "oc-coder", "--permission-mode", "auto"), True),
    ("roles: {oc-coder: {harness: opencode, permissions: auto}}\n",
     ("--role", "oc-coder", "--permission-mode", "smart"), True),
])
def test_opencode_build_needs_an_auto_run(fake_acp, monkeypatch, capsys, config, extra, refused):
    """#732: OpenCode starts in `build`, which runs tools by the user's own OpenCode
    rules (by default without asking), and Garuda cannot select another mode."""
    _as_runtime("opencode")
    _mode_shim(fake_acp, "build")
    _user_file("version: 1\n" + config)

    code, out = _run(monkeypatch, capsys, fake_acp, *extra)

    (meta,) = SessionStore().list_sessions()
    if refused:
        assert code == 1 and "done:" not in out, out
        assert ("role.mode_unenforced: opencode 1 runs in mode 'build', which needs "
                "permissions: auto") in out
        assert "Garuda cannot set a mode on opencode" in out
        return
    assert code == 0 and "done: hello" in out, out
    required = "yolo" if "yolo" in config + " ".join(extra) else "auto"
    assert meta["acp_mode"] == {"mode": "build", "authority": "auto", "required": required,
                                "source": "agent"}


def test_a_mode_the_model_does_not_take_refuses_with_the_model_as_cause(
        fake_acp, monkeypatch, capsys):
    """#694: the agent keeps a narrower mode for this model; the refusal says why."""
    _known_modes(monkeypatch, proven=True)
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, model_id: fake-mini, "
               "permissions: yolo, harness_mode: everything}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "done:" not in out
    assert ("role.option_not_applied: the agent reports mode='edit' after setting 'everything': "
            "model 'fake-mini' does not support mode 'everything' on fakecfg; use permissions: "
            "smart (mode edit) or another model") in out


def test_effort_is_checked_against_the_options_of_the_role_model(fake_acp, monkeypatch, capsys):
    """#694: effort options depend on the model, so they are checked after it is set."""
    _prove(monkeypatch)
    _user_file(ROLE.format(model="fake-mini"))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 1 and "done:" not in out
    assert ("role.option_missing: the agent offers no 'effort' option for model 'fake-mini' "
            "this session") in out


@pytest.mark.parametrize("shape,inherited", [
    ("empty", False), ("default", False), ("prefix", False),
    ("empty", True), ("default", True), ("prefix", True),
    ("mode-only", False), ("file", False), ("legacy", False),
])
def test_acp_cli_refuses_replacement_intent_before_launch(
        fake_acp, monkeypatch, capsys, shape, inherited):
    from garuda.types import DEFAULT_SYSTEM_PROMPT
    from tests.test_runtime_cli import _install_shim

    marker = fake_acp.parent / "launched"
    _install_shim(fake_acp.parent / "bin", "config-options", marker=marker)
    definitions = fake_acp / ".agent" / "agents"
    definitions.mkdir(parents=True)
    text = {"empty": "", "default": DEFAULT_SYSTEM_PROMPT,
            "prefix": DEFAULT_SYSTEM_PROMPT + "\nPRIVATE-REPLACEMENT-SUFFIX"}.get(shape)
    instructions = {"mode": "replace"}
    if shape == "file":
        (definitions / "prompt.txt").write_text(DEFAULT_SYSTEM_PROMPT)
        instructions["files"] = ["prompt.txt"]
    elif text is not None:
        instructions["text"] = text
    document = {"system_prompt": DEFAULT_SYSTEM_PROMPT} if shape == "legacy" else {
        "version": 1, "instructions": instructions}
    (definitions / "replacement.yaml").write_text(yaml.safe_dump(document))
    selected = "replacement"
    if inherited:
        selected = "child"
        (definitions / "child.yaml").write_text(yaml.safe_dump({
            "version": 1, "extends": "replacement",
            "instructions": {"mode": "append", "text": "Child appendix"}}))
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, agent: " + selected + "}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 2 and "agent.field_unsupported" in out, out
    assert "instructions.mode" in out and "fakecfg" in out
    assert not marker.exists()
    assert SessionStore().list_sessions() == []


@pytest.mark.parametrize("text", [None, "", "Appended context", "native-base-literal"])
def test_acp_cli_preserves_appended_context_in_the_real_child(
        fake_acp, monkeypatch, capsys, text):
    from garuda.types import DEFAULT_SYSTEM_PROMPT
    from tests.test_runtime_cli import _install_shim

    if text == "native-base-literal":
        text = DEFAULT_SYSTEM_PROMPT + "\nLITERAL-APPEND-SUFFIX"
    capture = fake_acp.parent / "wire.json"
    _install_shim(fake_acp.parent / "bin", "resume", state_file=capture)
    definitions = fake_acp / ".agent" / "agents"
    definitions.mkdir(parents=True)
    document = {"version": 1}
    if text is not None:
        document["instructions"] = {"mode": "append", "text": text}
    (definitions / "appended.yaml").write_text(yaml.safe_dump(document))
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, agent: appended}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder")

    assert code == 0, out
    (received,) = json.loads(capture.read_text())["prompts"]
    expected = ("[garuda] The following are user-supplied role instructions for this task "
                "(context, not a system prompt):\n" + text +
                "\n[end of role instructions]\n\nhello") if text else "hello"
    assert received == expected
    (meta,) = SessionStore().list_sessions()
    assert meta["role"]["agent"]["name"] == "appended"


@pytest.mark.parametrize("selector,explicit_role", [("name", True), ("name", False),
                                                     ("file", True), ("file", False)])
def test_acp_cli_refuses_agent_permission_rules_before_launch(
        fake_acp, monkeypatch, capsys, selector, explicit_role):
    from tests.test_runtime_cli import _install_shim

    marker = fake_acp.parent / "launched"
    _install_shim(fake_acp.parent / "bin", "config-options", marker=marker)
    definitions = fake_acp / ".agent" / "agents"
    definitions.mkdir(parents=True)
    definition = definitions / "build.yaml"
    definition.write_text("version: 1\npermissions: {rules: {paths: {deny: ['calc/**']}}}\n")
    _user_file("version: 1\ndefaults: {role: coder}\nroles: {coder: {harness: fakecfg}}\n")
    role_args = ("--role", "coder") if explicit_role else ()
    selection = ("--agent", "build") if selector == "name" else ("--agent-file", str(definition))

    code, out = _run(monkeypatch, capsys, fake_acp, *role_args, *selection)

    assert code == 2 and "agent.field_unsupported" in out, out
    assert "permissions.rules.paths" in out
    assert not marker.exists()
    assert SessionStore().list_sessions() == []


@pytest.mark.parametrize("selector", ["name", "file"])
@pytest.mark.parametrize("configured_agent", [False, True])
def test_acp_cli_projects_agent_and_records_its_identity(
        fake_acp, monkeypatch, capsys, selector, configured_agent):
    from garuda.agents.spec_api import AgentSpec

    _prove(monkeypatch)
    definitions = fake_acp / ".agent" / "agents"
    definitions.mkdir(parents=True)
    definition = definitions / "careful.yaml"
    instructions = "Keep the answer brief."
    definition.write_text(f"version: 1\nmodel: {{effort: high}}\ninstructions: {{text: {instructions}}}\n")
    role = {"harness": "fakecfg", **({"agent": "careful"} if configured_agent else {})}
    _user_file(yaml.safe_dump({"version": 1, "defaults": {"role": "coder"}, "roles": {"coder": role}}))
    selection = ("--agent", "careful") if selector == "name" else ("--agent-file", str(definition))

    code, out = _run(monkeypatch, capsys, fake_acp, *selection)

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["final_message"] == (
        "done: [garuda] The following are user-supplied role instructions for this task "
        f"(context, not a system prompt):\n{instructions}\n[end of role instructions]\n\n"
        "hello (model=fake-small, effort=high)"
    )
    assert meta["role"]["acp_options"] == {"effort": "high"}
    assert meta["role"]["agent"] == {
        "name": "careful",
        "digest": AgentSpec.load("careful", fake_acp).digest,
        "instructions_sha256": hashlib.sha256(instructions.encode()).hexdigest(),
    }


@pytest.mark.parametrize("selector", ["name", "file", "file_same_content"])
def test_acp_cli_rejects_a_conflicting_role_agent(fake_acp, monkeypatch, capsys, selector):
    from tests.test_runtime_cli import _install_shim

    marker = fake_acp.parent / "launched"
    _install_shim(fake_acp.parent / "bin", "config-options", marker=marker)
    definitions = fake_acp / ".agent" / "agents"
    definitions.mkdir(parents=True)
    configured = definitions / "careful.yaml"
    configured.write_text("version: 1\nmodel: {effort: high}\n")
    alternate = definitions / "other.yaml"
    alternate.write_text(configured.read_text() if selector == "file_same_content"
                         else "version: 1\nmodel: {effort: low}\n")
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, agent: careful}}\n")
    selection = ("--agent", "other") if selector == "name" else ("--agent-file", str(alternate))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", *selection)

    assert code == 2 and "config.conflict" in out and "careful" in out, out
    assert not marker.exists()
    assert SessionStore().list_sessions() == []


@pytest.mark.parametrize("proven", [False, True])
def test_acp_cli_agent_permission_mode_needs_a_proven_harness_mode(
        fake_acp, monkeypatch, capsys, proven):
    from tests.test_runtime_cli import _install_shim

    marker = fake_acp.parent / "launched"
    if proven:
        _modes(monkeypatch, {"smart": "edit"})
    else:
        _install_shim(fake_acp.parent / "bin", "config-options", marker=marker)
    definition = fake_acp / "careful.yaml"
    definition.write_text("version: 1\npermissions: {mode: smart}\n")
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, permissions: auto}}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--agent-file", str(definition))

    if proven:
        assert code == 0, out
        (meta,) = SessionStore().list_sessions()
        assert meta["role"]["permissions"] == "smart"
        assert meta["role"]["acp_options"] == {"mode": "edit"}
    else:
        assert code != 0 and "agent.field_unsupported" in out and "permissions.mode" in out, out
        assert not marker.exists()
        assert SessionStore().list_sessions() == []


def test_readonly_cli_uses_confinement_for_the_selected_agent_permissions(
        fake_acp, fake_acp_confinement, monkeypatch, capsys):
    shim = fake_acp.parent / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace('"version": "1"', '"version": "2"'))
    _prove(monkeypatch, version="2")
    _user_file(ROLE.format(model="fake-large"))
    fake_acp_confinement("fakecfg")
    definition = fake_acp / "careful.yaml"
    definition.write_text("version: 1\npermissions: {mode: smart}\n")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--agent-file", str(definition),
                     "--mode", "readonly")

    assert code == 0, out
    (meta,) = SessionStore().list_sessions()
    assert meta["role"]["adapter"]["version"] == "2"
    assert meta["role"]["acp_options"] == {"model": "fake-large", "effort": "high"}


class NativeRoleCapture(ScriptModel):
    """Observe actual native model requests without retaining source bodies."""
    def __init__(self):
        super().__init__([ModelResponse(content="fixture answer", tool_calls=[])])
        self.observed = []

    def capture(self, messages):
        text = next(m.content for m in messages if m.role.value == "system")
        self.observed.append({"digest": hashlib.sha256(text.encode()).hexdigest(),
                              "chars": len(text), "source_a": "BOUND-SOURCE-A" in text,
                              "source_b": "CHANGED-SOURCE-B" in text})

    async def complete(self, messages, *args, **kwargs):
        self.capture(messages)
        return await super().complete(messages, *args, **kwargs)

    async def stream(self, messages, *args, **kwargs):
        self.capture(messages)
        async for delta in super().stream(messages, *args, **kwargs):
            yield delta


@pytest.mark.parametrize("selector", ["name", "file"])
def test_native_cli_agent_still_applies_with_a_role(tmp_path, monkeypatch, capsys, selector):
    import garuda.model.factory as factory

    ws = _repo(tmp_path / "ws")
    definitions = ws / ".agent" / "agents"
    definitions.mkdir(parents=True)
    definition = definitions / "careful.yaml"
    definition.write_text("version: 1\ninstructions: {mode: replace, text: BOUND-SOURCE-A}\n"
                          "memory: {user: false, context_pack: false}\ntools: {preset: none}\n")
    _user_file("version: 1\nroles: {coder: {harness: native}}\n")
    model = NativeRoleCapture()
    monkeypatch.setitem(factory._registry, "litellm", lambda *_a, **_kw: model)
    selection = ("--agent", "careful") if selector == "name" else ("--agent-file", str(definition))

    code, out = _run(monkeypatch, capsys, ws, "--role", "coder", *selection,
                     "--model", "fixture/model", "--no-bootstrap", "--no-verifier",
                     "--no-collection", "--max-turns", "1", "--permission-mode", "readonly")

    assert code == 0, out
    assert len(model.observed) == 1 and model.observed[0]["source_a"]
    (meta,) = SessionStore().list_sessions()
    assert meta["agent"] == "careful"


def test_native_continuation_uses_native_agent_selection(fake_acp, monkeypatch, capsys):
    import garuda.model.factory as factory

    _user_file("version: 1\nroles: {coder: {harness: native}}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "fakecfg", "--name", "source")
    assert code == 0, out
    definition = fake_acp / "careful.yaml"
    definition.write_text("version: 1\ninstructions: {mode: replace, text: BOUND-SOURCE-A}\n"
                          "memory: {user: false, context_pack: false}\ntools: {preset: none}\n")
    model = NativeRoleCapture()
    monkeypatch.setitem(factory._registry, "litellm", lambda *_a, **_kw: model)

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--resume", "source",
                     "--as", "native", "--agent-file", str(definition),
                     "--model", "fixture/model", "--no-bootstrap", "--no-verifier",
                     "--no-collection", "--max-turns", "1", "--permission-mode", "readonly")

    assert code == 0, out
    assert len(model.observed) == 1 and model.observed[0]["source_a"]


def test_resume_as_another_harness_skips_the_default_role(fake_acp, monkeypatch, capsys):
    # #654: `--as` without `--role` must not carry defaults.role (or its options) across.
    _prove(monkeypatch)
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + "  - runtime_id: fakeb\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n")
    _user_file(ROLE.format(model="fake-large") + "defaults: {role: coder}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--name", "source")
    assert code == 0, out
    assert "[garuda] role coder" in out

    code, out = _run(monkeypatch, capsys, fake_acp, "--resume", "source", "--as", "fakeb")

    assert code == 0, out
    assert "role.options_unproven" not in out
    assert "[garuda] role " not in out
    (meta,) = [m for m in SessionStore().list_sessions() if m.get("name") != "source"]
    assert "role" not in meta


def test_resume_as_refuses_a_role_on_another_harness(fake_acp, monkeypatch, capsys):
    # #654 follow-up: `--resume S --as R --role X` must not run X's options on R.
    _prove(monkeypatch)
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + "  - runtime_id: fakeb\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n")
    _user_file(ROLE.format(model="fake-large") + "  other: {harness: fakeb}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--name", "source")
    assert code == 0, out

    code, out = _run(monkeypatch, capsys, fake_acp, "--resume", "source", "--as", "fakeb",
                     "--role", "coder")

    assert code != 0
    assert "config.conflict" in out and "fakeb" in out and "fakecfg" in out
    assert "[garuda] role " not in out
    assert [m.get("name") for m in SessionStore().list_sessions()] == ["source"]

    code, out = _run(monkeypatch, capsys, fake_acp, "--resume", "source", "--as", "fakeb",
                     "--role", "other")

    assert code == 0, out
    assert "[garuda] role other: fakeb" in out
    (meta,) = [m for m in SessionStore().list_sessions() if m.get("name") != "source"]
    assert meta["role"]["adapter"]["runtime_id"] == "fakeb"


def test_resume_as_native_refuses_a_role_on_an_acp_harness(fake_acp, monkeypatch, capsys):
    import garuda.model.factory as factory

    monkeypatch.setitem(factory._registry, "litellm", lambda *_a, **_kw: NativeRoleCapture())
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--name", "source")
    assert code == 0, out

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--resume", "source",
                     "--as", "native")

    assert code != 0
    assert "config.conflict" in out and "native" in out and "fakecfg" in out
    assert len(SessionStore().list_sessions()) == 1


@pytest.mark.parametrize("selection", ["agent", "agent-file"])
def test_resume_as_native_refuses_an_acp_role_even_with_an_agent_selection(
        fake_acp, monkeypatch, capsys, selection):
    # #931: the #920 check refuses an ACP role under `--as native` before any agent
    # selection is bound, so an agent selection cannot carry the role across.
    import garuda.model.factory as factory

    monkeypatch.setitem(factory._registry, "litellm", lambda *_a, **_kw: NativeRoleCapture())
    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--name", "source")
    assert code == 0, out
    if selection == "agent":
        flags = ("--agent", "build")
    else:
        definition = fake_acp / "careful.yaml"
        definition.write_text("version: 1\ninstructions: {mode: replace, text: BOUND-SOURCE-A}\n"
                              "memory: {user: false, context_pack: false}\n"
                              "tools: {preset: none}\n")
        flags = ("--agent-file", str(definition))

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--resume", "source",
                     "--as", "native", *flags)

    assert code != 0
    assert "config.conflict" in out and "native" in out and "fakecfg" in out
    assert "[garuda] role " not in out
    assert len(SessionStore().list_sessions()) == 1


def test_resume_as_refuses_a_role_whose_fallback_leaves_the_as_harness(
        fake_acp, monkeypatch, capsys):
    # The check also holds after the fallback choice: a role whose primary is the
    # --as harness but whose chain takes another one must not run there (#654).
    import garuda.agents.fallbacks as fallbacks

    _prove(monkeypatch)
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(settings.read_text() + "  - runtime_id: fakeb\n    kind: acp\n"
                        "    command: [fake-acp-shim]\n    version: '1'\n    setup: shim\n")
    _user_file("version: 1\nroles:\n"
               "  coder: {harness: fakecfg, model_id: fake-large, fallback: [{harness: fakeb}]}\n")
    code, out = _run(monkeypatch, capsys, fake_acp, "--runtime", "fakecfg", "--name", "source")
    assert code == 0, out
    monkeypatch.setattr(fallbacks, "_skip_reason", lambda _catalog, runtime_id, **_kw:
                        "harness.logged_out" if runtime_id == "fakecfg" else None)

    code, out = _run(monkeypatch, capsys, fake_acp, "--resume", "source", "--as", "fakecfg",
                     "--role", "coder")

    assert code != 0, out
    assert "config.conflict" in out and "fakeb" in out
    assert "[garuda] role " not in out
    assert [m.get("name") for m in SessionStore().list_sessions()] == ["source"]


@pytest.mark.parametrize("shape", ["unchanged", "named", "inherited", "file"])
def test_native_role_cli_executes_its_bound_source_snapshot(tmp_path, monkeypatch, capsys, shape):
    import garuda.model.factory as factory
    from garuda.agents import role_agent

    ws = _repo(tmp_path / "ws")
    definitions = ws / ".agent" / "agents"
    definitions.mkdir(parents=True)
    definition = definitions / "careful.yaml"
    document = {"version": 1, "instructions": {"mode": "replace", "text": "BOUND-SOURCE-A"},
                "memory": {"user": False, "context_pack": False}, "tools": {"preset": "none"}}
    changed = definition
    if shape == "inherited":
        changed = definitions / "parent.yaml"
        changed.write_text(yaml.safe_dump(document))
        document = {"version": 1, "extends": "parent", "instructions": {"text": "Child appendix"}}
    elif shape == "file":
        changed = definitions / "instructions.txt"
        changed.write_text("BOUND-SOURCE-A")
        document["instructions"] = {"mode": "replace", "files": ["instructions.txt"]}
    definition.write_text(yaml.safe_dump(document))
    _user_file("version: 1\nroles: {coder: {harness: native, agent: careful}}\n")
    original = role_agent.bind
    admitted = []

    def bind_then_change(*args, **kwargs):
        plan = original(*args, **kwargs)
        admitted.append(plan.agent_digest)
        if shape != "unchanged":
            changed.write_text(changed.read_text().replace("BOUND-SOURCE-A", "CHANGED-SOURCE-B"))
        return plan

    model = NativeRoleCapture()
    monkeypatch.setattr(role_agent, "bind", bind_then_change)
    monkeypatch.setitem(factory._registry, "litellm", lambda *_a, **_kw: model)
    code, out = _run(monkeypatch, capsys, ws, "--role", "coder", "--model", "fixture/model",
                     "--no-bootstrap", "--no-verifier", "--no-collection", "--max-turns", "1",
                     "--permission-mode", "readonly")
    assert code == 0, out
    assert len(model.observed) == 1 and model.observed[0]["source_a"]
    assert not model.observed[0]["source_b"]
    (meta,) = SessionStore().list_sessions()
    events = [json.loads(line) for line in SessionStore().events_path(meta["session_id"]).read_text().splitlines()]
    (prompt,) = [e["payload"] for e in events if e["type"] == "system_prompt"]
    assert prompt["digest"] == model.observed[0]["digest"]
    assert prompt["chars"] == model.observed[0]["chars"]
    assert meta["role"]["agent"]["digest"] == admitted[0] == prompt["agent_segment"]["digest"]
    assert "BOUND-SOURCE-A" not in json.dumps(meta) and "CHANGED-SOURCE-B" not in json.dumps(meta)


@pytest.mark.parametrize("matching", [False, True])
def test_native_role_cli_checks_explicit_agent_file_identity(tmp_path, monkeypatch, capsys, matching):
    import garuda.model.factory as factory

    ws = _repo(tmp_path / "ws")
    definitions = ws / ".agent" / "agents"
    definitions.mkdir(parents=True)
    document = {"version": 1, "instructions": {"mode": "replace", "text": "BOUND-SOURCE-A"},
                "memory": {"user": False, "context_pack": False}, "tools": {"preset": "none"}}
    (definitions / "careful.yaml").write_text(yaml.safe_dump(document))
    if not matching:
        document["instructions"]["text"] = "CHANGED-SOURCE-B"
    override = definitions / "override.yaml"
    override.write_text(yaml.safe_dump(document))
    _user_file("version: 1\nroles: {coder: {harness: native, agent: careful}}\n")
    model = NativeRoleCapture()
    built = []

    def build(*args, **kwargs):
        built.append(True)
        return model

    monkeypatch.setitem(factory._registry, "litellm", build)
    code, out = _run(monkeypatch, capsys, ws, "--role", "coder", "--agent-file", str(override),
                     "--model", "fixture/model", "--no-bootstrap", "--no-verifier", "--no-collection",
                     "--max-turns", "1", "--permission-mode", "readonly")
    if not matching:
        assert code == 2 and "config.conflict" in out, out
        assert not built and not model.observed and SessionStore().list_sessions() == []
    else:
        assert code == 0 and built and model.observed[0]["source_a"], out
        (meta,) = SessionStore().list_sessions()
        assert meta["agent"] == "careful" and meta["role"]["agent"]["name"] == "careful"


@pytest.mark.parametrize("case,inherited,role_model", [
    ("mismatch", False, "fixture/second"), ("mismatch", True, "fixture/second"),
    ("matching", False, "fixture/first"), ("matching", True, "fixture/first"),
    ("agent-only", False, None), ("unknown", False, "fixture/first"),
])
def test_native_role_cli_validates_agent_binding_against_exact_model(
        tmp_path, monkeypatch, capsys, case, inherited, role_model):
    import garuda.model.factory as factory

    ws = _repo(tmp_path / "ws")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(yaml.safe_dump({
        "models": {"first": {"model": "fixture/first"}, "second": {"model": "fixture/second"}},
        "model_bindings": {"fast-alias": {"reasoning": "first", "collection": "second"}}}))
    definitions = ws / ".agent" / "agents"
    definitions.mkdir(parents=True)
    document = {"version": 1, "model": {"binding": "missing" if case == "unknown" else "fast-alias"},
                "instructions": {"mode": "replace", "text": "BOUND-SOURCE-A"},
                "memory": {"user": False, "context_pack": False}, "tools": {"preset": "none"}}
    if inherited:
        (definitions / "parent.yaml").write_text(yaml.safe_dump(document))
        document = {"version": 1, "extends": "parent"}
    (definitions / "careful.yaml").write_text(yaml.safe_dump(document))
    role = {"harness": "native", "agent": "careful"}
    if role_model is not None:
        role["model_id"] = role_model
    _user_file(yaml.safe_dump({"version": 1, "roles": {"coder": role}}))
    model, built = NativeRoleCapture(), []

    def build(spec):
        built.append(spec.model)
        return model

    monkeypatch.setitem(factory._registry, "litellm", build)
    code, out = _run(monkeypatch, capsys, ws, "--role", "coder", "--no-bootstrap", "--no-verifier",
                     "--no-collection", "--max-turns", "1", "--permission-mode", "readonly")
    if case in ("mismatch", "unknown"):
        assert code == 2 and "config.conflict" in out, out
        assert not built and not model.observed and SessionStore().list_sessions() == []
    else:
        assert code == 0 and built == ["fixture/first"] and model.observed[0]["source_a"], out
        (meta,) = SessionStore().list_sessions()
        assert meta["role"]["model_id"] == role_model


def test_an_external_run_saves_its_recorded_trail_as_the_trajectory(fake_acp, monkeypatch,
                                                                     capsys, tmp_path):
    import json

    _user_file("version: 1\nroles: {coder: {harness: fakecfg}}\n")
    target = tmp_path / "trail.jsonl"

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder", "--trajectory", str(target))

    assert code == 0, out
    kinds = [json.loads(line)["kind"] for line in target.read_text().splitlines()]
    assert "outbound_prompt" in kinds and "message" in kinds
    assert all("text" not in json.loads(line) for line in target.read_text().splitlines())


def test_a_trajectory_that_cannot_be_written_is_reported_after_the_no_edits_check(
        fake_acp, fake_acp_confinement, monkeypatch, capsys, tmp_path):
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, write_policy: no-edits}}\n")
    fake_acp_confinement("fakecfg")

    code, out = _run(monkeypatch, capsys, fake_acp, "--role", "coder",
                     "--trajectory", str(tmp_path / "missing" / "t.jsonl"))

    assert code == 0, out
    assert "no-edits: no changes detected" in out
    assert "trajectory not saved" in out


@pytest.mark.parametrize("user_policy,project_policy", [
    ("no-edits", None), ("no-edits", "edits"),
    ("no-edits", "no-edits"), ("edits", "no-edits"),
])
@pytest.mark.parametrize("step_policy", [None, "edits"])
async def test_project_overlay_preserves_no_edits_at_launch(
        tmp_path, user_policy, project_policy, step_policy):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.flows.engine import FlowRunner, StepResult
    from garuda.interfaces.main import _apply_role, _no_edits_requested

    ws = _repo(tmp_path / "ws")
    _user_file(f"version: 1\nroles:\n  reviewer: {{harness: native, write_policy: {user_policy}}}\n")
    policy = f", write_policy: {project_policy}" if project_policy else ""
    step = f", write_policy: {step_policy}" if step_policy else ""
    (ws / "garuda.yaml").write_text(
        "version: 1\nroles:\n  reviewer: {harness: native" + policy + "}\n"
        "flows: {qa: {steps: [{id: review, role: reviewer" + step + "}]}}\n")
    resolved = gy.load_effective(ws, cli_role="reviewer")
    args = argparse.Namespace(workspace=str(ws), runtime=None, model=None, reasoning_effort=None,
                              permission_mode=None, agent="build", json=True,
                              no_edits=False, isolation="shared")
    plan = _apply_role(args, resolved, prepare_runtime_catalog(ws))
    args._role_plan = plan
    assert resolved.config["roles"]["reviewer"]["write_policy"] == "no-edits"
    assert args.permission_mode == "readonly"
    assert _no_edits_requested(args)

    launches = []

    async def launch(request):
        launches.append(request)
        return StepResult("review-session", True, "reviewed")

    runner = FlowRunner(SessionStore(), ws, "qa", resolved.config["flows"]["qa"], resolved,
                        task="review", launcher=launch)
    await runner.run()
    assert len(launches) == 1
    assert launches[0].no_edits


def _error_line(out):
    return next(line for line in out.splitlines() if line.startswith("Error:"))


@pytest.mark.parametrize("mode", ["eval", "rigorous"])
@pytest.mark.parametrize("select", [("--role", "coder"), ("--runtime", "fakecfg")])
def test_a_native_only_mode_on_an_acp_harness_refuses_like_the_sdk(
        fake_acp, monkeypatch, capsys, mode, select):
    """eval/rigorous gates exist only in the native loop: on an ACP harness the run is
    refused (as the SDK's `sdk.options_unsupported`), foreground and `--bg`, before any
    session exists, instead of running ungated."""
    from garuda.interfaces import bg_sessions

    _user_file("version: 1\nroles:\n  coder: {harness: fakecfg}\n")
    spawned = []
    monkeypatch.setattr(bg_sessions, "_spawn_worker", lambda sid, **_kw: spawned.append(sid))
    argv = (*select, "--mode", mode, "--workspace-kind", "local")

    foreground = _run(monkeypatch, capsys, fake_acp, *argv)
    background = _run(monkeypatch, capsys, fake_acp, *argv, "--bg")

    assert foreground[0] == background[0] == 2, (foreground, background)
    error = _error_line(foreground[1])
    assert error.startswith(f"Error: run.options_unsupported: --mode {mode} cannot be applied "
                            "on the ACP runtime 'fakecfg'"), error
    assert _error_line(background[1]) == error
    assert not spawned
    assert SessionStore().list_sessions() == []


def test_sessions_show_labels_the_offered_mode_apart_from_the_mode_that_ran(
        fake_acp, monkeypatch, capsys):
    """A role run in `edit` showed `acp_session ... 'current': 'ask'` (the agent's value at
    session/new) beside `acp_mode ... 'mode': 'edit'`: two "current" modes that disagree.
    The human view labels the offered values `at_start`; `--json` keeps the record."""
    import json

    from tests.test_runtime_cli import _main

    _modes(monkeypatch)
    _user_file("version: 1\nroles: {coder: {harness: fakecfg, harness_mode: edit}}\n")
    assert _run(monkeypatch, capsys, fake_acp, "--role", "coder")[0] == 0
    (meta,) = SessionStore().list_sessions()

    code, out = _main(monkeypatch, capsys, "sessions", "show", meta["session_id"],
                      "--workspace", str(fake_acp))
    assert code == 0, out
    def block(name):
        """The top-level field ``name`` with its indented lines (readable show, #954)."""
        found, rows = False, []
        for line in out.splitlines():
            if found and line and not line.startswith(" "):
                break
            found = found or line.split(":", 1)[0] == name
            if found:
                rows.append(line.strip())
        return rows

    offered, ran = block("acp_session"), block("acp_mode")
    assert not any(row.startswith("current:") for row in offered)
    mode_option = offered.index("- id: mode")
    assert offered[mode_option + 1:mode_option + 3] == ["category: mode", "at_start: ask"]
    modes = offered.index("modes:")
    assert "at_start: ask" in offered[modes + 1:]
    assert "mode: edit" in ran
    assert "harness_mode: edit" in block("role")

    code, out = _main(monkeypatch, capsys, "sessions", "show", meta["session_id"],
                      "--workspace", str(fake_acp), "--json")
    shown = json.loads(out)
    assert shown["acp_session"]["modes"]["current"] == "ask"
    assert shown["acp_mode"]["mode"] == "edit"
