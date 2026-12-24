"""`garuda init`, `doctor`, `config show` and the diagnostics registry (#158, C.4)."""

import ast
import importlib
import json
import os
import stat
import string
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from garuda.acp.login_probe import LoginState, classify, probe_login
from garuda.config import garuda_yaml as gy
from garuda.config import project_trust as pt
from garuda.diagnostics import REGISTRY, diagnostic
from garuda.interfaces import onboarding


def _repo(path: Path) -> Path:
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


def _main(monkeypatch, capsys, *argv):
    from tests.test_runtime_cli import _main as main

    return main(monkeypatch, capsys, *argv)


# --- registry -------------------------------------------------------------------------


def test_every_code_has_a_fix_that_formats():
    for code, template in REGISTRY.items():
        assert template.strip(), code
        fields = {name: "x" for _, name, _, _ in string.Formatter().parse(template) if name}
        assert diagnostic(code, "m", **fields).fix


def test_an_unregistered_code_keeps_its_message_instead_of_crashing():
    found = diagnostic("no.such.code", "what went wrong", level="error", path="x")
    assert (found.code, found.message, found.level) == ("no.such.code", "what went wrong", "error")
    assert "garuda config check" in found.fix


def _raised_config_codes() -> dict[str, str]:
    """Every code the source gives a ``GarudaConfigError`` or ``diagnostic()``, with where."""
    package = Path(gy.__file__).parents[1]
    found = {}
    for file in sorted(package.rglob("*.py")):
        source = file.read_text(encoding="utf-8")
        if "GarudaConfigError" not in source and "diagnostic(" not in source:
            continue
        module = ".".join(("garuda", *file.relative_to(package).with_suffix("").parts))
        for call in (n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call)):
            name = getattr(call.func, "attr", getattr(call.func, "id", None))
            if name in ("GarudaConfigError", "diagnostic"):
                code = call.args[0] if call.args else None
            elif name in ("_fail", "fail") and file.name == "garuda_yaml.py":
                code = next((k.value for k in call.keywords if k.arg == "code"), None)
            else:
                continue
            for node in ast.walk(code) if code is not None else ():
                value = None
                if isinstance(node, ast.Constant):
                    value = node.value
                elif isinstance(node, ast.Attribute) and node.attr.isupper():  # orchestrate.CONFIG_DISABLED
                    value = getattr(importlib.import_module(f"garuda.flows.{node.value.id}"), node.attr)
                elif isinstance(node, ast.Name) and node.id.isupper():
                    value = getattr(importlib.import_module(module), node.id)
                if isinstance(value, str) and "." in value:
                    found[value] = f"{module}:{call.lineno}"
    return found


def test_every_raised_config_code_is_registered():
    codes = _raised_config_codes()
    assert {"config.invalid", "config.orchestrate_disabled", "flow.branching_disabled",
            "fork.role_not_native"} <= set(codes)  # the scan sees literals and constants
    assert {code: at for code, at in codes.items() if code not in REGISTRY} == {}


def test_doctor_and_setup_survive_a_flow_whose_switch_is_off(tmp_path):
    """Both crashed with a KeyError on the code of the very problem to explain."""
    from garuda.core.setup_view import setup

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump({"version": 1, "roles": {
        "lead": {"harness": "native", "model_id": "a/b"}}, "flows": {"team": {"steps": [
            {"id": "solve", "orchestrate": {"lead": "lead", "agents": {"one": {
                "role": "lead", "prompt": "Do the task."}}}, "outputs": ["summary"]}]}}}))
    (found,), resolved = onboarding._config_diagnostics(tmp_path)
    assert resolved is None and found.code == "config.orchestrate_disabled"
    assert "orchestrate: true" in found.fix and "flows.team" in found.fix
    assert "config.orchestrate_disabled" in json.dumps(setup(str(tmp_path)), default=str)


# --- login probe ------------------------------------------------------------------------


def _manifest(rid="fakeA"):
    probe = SimpleNamespace(argv=("fake-status",), authenticated_pattern=r"Logged in",
                            unauthenticated_pattern=r"Not logged in")
    return SimpleNamespace(runtime_id=rid, auth_probe=probe)


@pytest.mark.parametrize("outcome, state", [
    ((0, "Logged in as someone"), LoginState.AUTHENTICATED),
    ((1, "Error: Not logged in"), LoginState.LOGGED_OUT),
    ((0, "Not logged in"), LoginState.LOGGED_OUT),
    ("timeout", LoginState.TIMEOUT),
    (None, LoginState.FAILED),
    ((2, "segfault"), LoginState.FAILED),
    ((0, "{malformed"), LoginState.UNRECOGNIZED),
])
def test_login_answers_are_kept_apart(outcome, state):
    assert classify(_manifest(), outcome) is state


def test_only_the_conclusion_is_cached_for_a_minute():
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        return 0, "Logged in as alice@example.com"

    assert probe_login(_manifest(), run=run, now=1000.0) is LoginState.AUTHENTICATED
    assert probe_login(_manifest(), run=run, now=1059.0) is LoginState.AUTHENTICATED
    assert len(calls) == 1
    probe_login(_manifest(), run=run, now=1061.0)
    assert len(calls) == 2
    from garuda.acp.login_probe import _cache_path

    assert "alice" not in _cache_path().read_text()
    assert probe_login(SimpleNamespace(runtime_id="x", auth_probe=None)) is LoginState.NO_PROBE


# --- doctor -----------------------------------------------------------------------------


@pytest.fixture
def two_harnesses(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("fake-a", "fake-b"):
        path = bin_dir / name
        path.write_text("#!/bin/sh\necho 1.2.3\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    # Only these fakes and the system tools: an installed harness on the
    # developer's machine must not change what the tests see.
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(
        "runtimes:\n"
        + "".join(
            f"  - runtime_id: {rid}\n    kind: acp\n    command: [{cmd}]\n    version: '1'\n"
            f"    setup: install {cmd}\n"
            f"    auth_probe: {{argv: [{cmd}, status], authenticated_pattern: 'Logged in',"
            " unauthenticated_pattern: 'Not logged in'}\n"
            for rid, cmd in (("fakea", "fake-a"), ("fakeb", "fake-b"))
        )
    )
    return _repo(tmp_path / "ws")


def _codes(report):
    return {d.code for d in report}


def test_doctor_probes_only_the_harnesses_your_roles_use(two_harnesses, monkeypatch):
    from garuda.agents.setup import RuntimeCatalog

    gy.user_path().write_text("version: 1\nroles: {coder: {harness: fakea}}\n")
    probed = []
    real = RuntimeCatalog.discover

    def discover(self, *, only=None, cache_ttl=None):
        assert only is not None, "doctor must not probe every harness"
        probed.extend(only)
        return real(self, only=only, cache_ttl=cache_ttl)

    monkeypatch.setattr(RuntimeCatalog, "discover", discover)
    logins = []

    report = onboarding.doctor_report(
        two_harnesses, login_run=lambda argv, t: logins.append(argv) or (1, "Not logged in"))

    assert probed == ["fakea"] and logins == [("fake-a", "status")]
    by_runtime = {d.message.split(":")[0].split()[0]: d.code for d in report
                  if d.code.startswith("harness.")}
    assert by_runtime["fakea"] == "harness.logged_out"
    assert by_runtime["fakeb"] == "harness.not_checked"
    assert {code for rid, code in by_runtime.items() if rid != "fakea"} == {"harness.not_checked"}
    assert "config.ok" in _codes(report)


def test_doctor_checks_a_harness_used_only_as_a_role_fallback(two_harnesses, monkeypatch, capsys):
    """#680: a fallback harness is used by your roles; missing, it is a warning."""
    gy.user_path().write_text(
        "version: 1\nroles: {coder: {harness: fakea, fallback: [{harness: fakeb}]}}\n")
    report = onboarding.doctor_report(two_harnesses, login_run=lambda argv, t: (0, "Logged in"))
    by_runtime = {d.message.split(":")[0].split()[0]: d for d in report
                  if d.code.startswith("harness.")}
    assert by_runtime["fakeb"].code == "harness.ok"

    (two_harnesses.parent / "bin" / "fake-b").unlink()
    report = onboarding.doctor_report(two_harnesses, login_run=lambda argv, t: (0, "Logged in"))
    missing = [d for d in report if d.code == "harness.cli_missing"]
    assert len(missing) == 1 and missing[0].message.startswith("fakeb:")
    assert missing[0].level == "warning" and "fallback" in missing[0].message
    assert "install fake-b" in missing[0].fix
    assert not [d for d in report if d.code == "harness.not_checked" and "fakeb" in d.message]

    from garuda.acp.login_probe import _cache_path

    _cache_path().unlink()  # login conclusions are cached for a minute
    report = onboarding.doctor_report(
        two_harnesses, login_run=lambda argv, t: (1, "Not logged in"))
    primary = [d for d in report if d.code == "harness.logged_out"]
    assert [d.level for d in primary] == ["error"]  # the role's own harness still fails doctor


@pytest.mark.parametrize("answer, code", [
    ((0, "Logged in"), "harness.ok"),
    ("timeout", "harness.login_timeout"),
    (None, "harness.login_probe_failed"),
    ((0, "???"), "harness.login_unrecognized"),
])
def test_doctor_reports_each_login_answer(two_harnesses, answer, code):
    report = onboarding.doctor_report(two_harnesses, runtimes=["fakeb"],
                                      login_run=lambda argv, t: answer)
    assert code in _codes(report)


def test_doctor_reports_a_missing_cli_and_an_invalid_file(two_harnesses, monkeypatch, capsys):
    (two_harnesses / "garuda.yaml").write_text("version: 1\nroles: {r: {harness: x, oops: 1}}\n")
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(two_harnesses), "--json")
    assert code == 1 and '"code": "config.invalid"' in out

    (two_harnesses / "garuda.yaml").unlink()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    report = onboarding.doctor_report(two_harnesses, runtimes=["fakea"])
    assert "harness.cli_missing" in _codes(report) and "config.missing" in _codes(report)


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("settings, keys", [
    pytest.param(None, (), id="missing"),
    pytest.param("", (), id="empty-file"),
    pytest.param("# Global settings\n# routing: {default_runtime: native}\n", (), id="comments-only"),
    *[
        pytest.param(f"{section}:\n  # No entries configured\n", (), id=f"null-{section}")
        for section in (
            "routing", "models", "model_bindings", "collection", "capacity", "runtimes",
            "language_servers", "reminders", "hooks", "agents", "disabled_runtimes",
        )
    ],
    pytest.param(
        "routing:\nmodels:\nmodel_bindings:\ncollection:\ncapacity:\nruntimes:\n"
        "language_servers:\nreminders:\nhooks:\nagents:\ndisabled_runtimes:\n",
        (), id="all-null-sections",
    ),
    pytest.param(
        "capacity: {native: 2}\nrouting: {default_runtime: native}\n"
        "models: {fast: {model: test/model}}\n"
        "model_bindings: {default: {reasoning: fast}}\n"
        "collection: {enabled: false}\nreminders: {rules: []}\n"
        "language_servers: []\nhooks: {}\nagents: {project_ceiling: smart}\n"
        "runtimes: []\ndisabled_runtimes: []\n",
        (), id="valid",
    ),
    pytest.param("capacity: {native: banana}\n", ("capacity.native",), id="one-section"),
    pytest.param("routing: 7\n", ("routing",), id="routing-scalar"),
    *[
        pytest.param(f"routing: {value}\n", ("routing",), id=f"routing-{label}")
        for label, value in (("zero", "0"), ("false", "false"),
                             ("empty-string", "''"), ("empty-sequence", "[]"))
    ],
    pytest.param(
        "capacity: {native: banana}\nrouting: 7\n",
        ("capacity.native", "routing"), id="issue-497",
    ),
    pytest.param(
        "capacity: {native: banana, unused: false}\nrouting: 7\nmodels: 7\n"
        "model_bindings: 7\ncollection: 7\nreminders: 7\nlanguage_servers: 7\n"
        "hooks: 7\nagents: 7\nruntimes: 7\ndisabled_runtimes: 7\n",
        ("capacity.native", "capacity.unused", "routing", "models", "model_bindings",
         "collection", "reminders", "language_servers", "hooks", "agents", "runtimes",
         "disabled_runtimes"), id="all-sections",
    ),
    pytest.param("capacity: [\n", ("(file)",), id="invalid-yaml"),
    pytest.param("- not-a-mapping\n", ("(file)",), id="non-mapping"),
    pytest.param("[]\n", ("(file)",), id="empty-sequence"),
    pytest.param("false\n", ("(file)",), id="false-scalar"),
    pytest.param("0\n", ("(file)",), id="zero-scalar"),
    pytest.param(
        "models: {fast: {model: 7}}\n"
        "model_bindings: {default: {reasoning: missing}}\n"
        "collection: {budget: {max_jobs_per_run: 0}}\n"
        "reminders: {rules: [{id: note, text: hi, when: {event: unsupported}}]}\n"
        "language_servers: [{name: broken}]\n"
        "hooks: {before_tool: [7]}\n",
        ("models", "model_bindings", "collection", "reminders", "language_servers", "hooks"),
        id="invalid-section-fields",
    ),
])
def test_doctor_validates_global_settings(tmp_path, monkeypatch, capsys, json_output,
                                         settings, keys):
    """The CLI diagnoses every section without losing structured output on errors."""
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    if settings is not None:
        path.write_text(settings)
    flags = ["--json"] if json_output else []
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(tmp_path), *flags)

    assert code == (1 if keys else 0), out
    if json_output:
        report = json.loads(out)
        errors = [item for item in report if item["level"] == "error"]
        assert len(errors) == len(keys), report
        for key in keys:
            assert any(item["code"] == "settings.invalid" and str(path) in item["message"]
                       and key in item["message"] and key in item["fix"]
                       and str(path) in item["fix"] for item in errors), report
    else:
        assert out.count("settings.invalid:") == len(keys), out
        for key in keys:
            assert any(str(path) in line and key in line for line in out.splitlines()), out
            assert any("fix:" in line and key in line and str(path) in line
                       for line in out.splitlines()), out


def test_doctor_does_not_execute_global_hooks(tmp_path, monkeypatch, capsys):
    marker = tmp_path / "hook-ran"
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        f"hooks:\n  session_start:\n    - command: 'touch {marker}'\n"
    )
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(tmp_path), "--json")
    assert code == 0, out
    assert not marker.exists()


@pytest.mark.parametrize("problem", ["directory", "invalid-utf8"])
def test_doctor_refuses_unreadable_global_settings(tmp_path, monkeypatch, capsys, problem):
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    if problem == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"\xff")
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(tmp_path), "--json")
    assert code == 1
    report = json.loads(out)
    assert any(item["code"] == "settings.invalid" and item["level"] == "error"
               and str(path) in item["message"] for item in report)


@pytest.mark.parametrize("key", ["load_project_tools", "trust_project_hooks"])
def test_doctor_reports_a_trust_flag_that_is_not_a_boolean(tmp_path, monkeypatch, capsys, key):
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(f'{key}: "false"\n')
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(tmp_path), "--json")
    assert code == 1
    assert any(item["code"] == "settings.invalid" and item["level"] == "error"
               and f"{key}: must be true or false" in item["message"] for item in json.loads(out))


def test_invalid_global_settings_prevent_harness_probes(tmp_path, monkeypatch, capsys):
    marker = tmp_path / "probed"
    command = tmp_path / "harness"
    command.write_text(f"#!/bin/sh\ntouch '{marker}'\necho 1.0\n")
    command.chmod(0o700)
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "capacity: {native: banana}\n"
        f"runtimes: [{{runtime_id: fakeprobe, kind: acp, command: ['{command}'], version: '1'}}]\n"
    )
    code, out = _main(monkeypatch, capsys, "doctor", "--workspace", str(tmp_path),
                      "--runtime", "fakeprobe", "--json")
    assert code == 1, out
    assert not marker.exists()


# --- init ----------------------------------------------------------------------------------


def test_init_proposes_roles_and_writes_only_when_confirmed(two_harnesses, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(two_harnesses),
                      "--model", "fakea=m-exact")
    # No terminal and no --yes: nothing written is a failure, not a success.
    assert code == 2 and "not written" in out and not gy.user_path().exists()
    assert "init.requires_confirmation" in out and "--yes" in out
    assert "flow plan-build-review: at most 7 invocations" in out and "cost unknown" in out

    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(two_harnesses),
                      "--model", "fakea=m-exact", "--yes")
    assert code == 0
    doc = gy.load_file(gy.user_path())
    assert set(doc["roles"]) == {"scout", "planner", "coder", "reviewer"}
    assert doc["roles"]["coder"] == {"harness": "fakea", "model_id": "m-exact"}
    assert doc["roles"]["reviewer"]["write_policy"] == "no-edits"


@pytest.fixture
def claude_and_codex(tmp_path, monkeypatch):
    """The packaged claude and codex harnesses, both on PATH (fakes; nothing runs)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude-agent-acp", "codex-acp"):
        path = bin_dir / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    return _repo(tmp_path / "ws")


def _catalog(ws):
    from garuda.agents.setup import prepare_runtime_catalog

    return prepare_runtime_catalog(str(ws))


def test_init_puts_every_role_on_claude_with_the_unconfined_guardrail(claude_and_codex):
    doc, lines = onboarding.init_proposal(_catalog(claude_and_codex), models={"claude": "haiku"})
    assert {role["harness"] for role in doc["roles"].values()} == {"claude"}
    assert doc["roles"]["coder"] == {"harness": "claude", "model_id": "haiku"}
    for name in ("scout", "planner", "reviewer"):
        role = doc["roles"][name]
        assert role == {"harness": "claude", "model_id": "haiku", "permissions": "smart",
                        "harness_mode": "default",
                        "approvals": {"allow": list(onboarding.GUARDRAIL_ALLOW)}}, name
    assert "harnesses" not in doc
    # The packaged flows, minus the no-edits steps that need confinement. The research
    # flow has none and names roles init does not propose, so it is not copied; nor are
    # dual-review and team-build, which name roles init does not propose (#1135), nor
    # gated-build, whose sign-off step is refused while signoff steps are off (#1142),
    # nor split-build-review, whose edit delegate step is refused while parallel edits
    # are off (#1136).
    from garuda.flows.packaged import FLOWS

    assert set(doc["flows"]) == {"plan-only", "pair", "plan-build-review",
                                 "scout-plan-build-review", "reviewed-plan"}
    assert {"research", "dual-review", "team-build", "gated-build",
            "split-build-review"} <= set(FLOWS)
    assert not {"lead", "qa", "second-reviewer"} & set(doc["roles"])
    for name, flow in doc["flows"].items():
        assert [s["role"] for s in flow["steps"]] == [s["role"] for s in FLOWS[name]["steps"]]
        assert not any("write_policy" in step for step in flow["steps"])
    note = next(line for line in lines if "NOT by Docker confinement" in line)
    assert "harnesses.claude.confinement.image" in note and onboarding.CONFINEMENT_DOCS in note
    assert not any("not found on PATH" in line for line in lines)
    assert gy.load_text(gy.dump(doc)) == doc


def test_init_does_not_copy_a_flow_that_needs_parallel_edits(claude_and_codex, monkeypatch):
    """#1136: a copy of split-build-review would make the proposed file invalid while
    approvals.parallel_edits is off, its default; so would one whose roles are all
    roles init proposes (lead: coder here), so the setting alone keeps it out."""
    from garuda.flows import packaged

    flow = packaged.FLOWS["split-build-review"]
    doc, _ = onboarding.init_proposal(_catalog(claude_and_codex))
    assert "split-build-review" not in doc["flows"] and "lead" not in doc["roles"]
    proposed_roles = {**flow, "steps": [
        {**step, "delegate": {**step["delegate"], "lead": "coder"}} if "delegate" in step
        else step for step in flow["steps"]]}
    assert set(packaged.required_roles(proposed_roles)) <= onboarding._PROPOSED_ROLES
    monkeypatch.setattr(packaged, "FLOWS", {**packaged.FLOWS,
                                            "split-build-review": proposed_roles})
    doc, _ = onboarding.init_proposal(_catalog(claude_and_codex))
    assert "split-build-review" not in doc["flows"]
    assert "parallel_edits" not in gy.dump(doc)
    gy.resolve(gy.parse(doc), None)  # the proposed file loads with the setting off
    assert "split-build-review" not in onboarding.FLOW_INVOCATIONS


def test_init_keeps_confined_no_edits_roles_when_an_image_is_configured(claude_and_codex):
    existing = gy.load_text("version: 1\nharnesses:\n  claude:\n"
                            "    confinement: {image: my-claude-acp:latest}\n")
    doc, lines = onboarding.init_proposal(_catalog(claude_and_codex), existing=existing)
    assert doc["roles"] == {
        "scout": {"harness": "claude", "permissions": "readonly", "write_policy": "no-edits"},
        "planner": {"harness": "claude", "permissions": "smart", "write_policy": "no-edits"},
        "coder": {"harness": "claude"},
        "reviewer": {"harness": "claude", "permissions": "smart", "write_policy": "no-edits"},
    }
    assert doc["harnesses"] == {"claude": {"confinement": {"image": "my-claude-acp:latest"}}}
    assert "flows" not in doc  # the packaged flows run confined
    assert not any("NOT by Docker confinement" in line for line in lines)
    assert any("my-claude-acp:latest" in line for line in lines)


def test_init_without_claude_keeps_spreading_roles_and_says_why(two_harnesses):
    doc, lines = onboarding.init_proposal(_catalog(two_harnesses))
    assert doc["roles"]["coder"] == {"harness": "fakea"}
    assert doc["roles"]["reviewer"]["write_policy"] == "no-edits"
    assert "flows" not in doc
    assert any("Claude Code (claude-agent-acp) was not found on PATH" in line for line in lines)


@pytest.mark.parametrize("command", [
    "git diff --output=notes.txt", "git log --oneline --output=x", "git grep -O vi foo",
    "rg --pre ./run.sh foo", "find . -delete", "git checkout -- a.py", "touch a", "git status -z",
])
def test_the_guardrail_allow_list_runs_nothing_that_writes(command):
    import fnmatch

    from garuda.acp.allow_list import pattern_problem

    assert all(pattern_problem(p) is None for p in onboarding.GUARDRAIL_ALLOW)
    assert not any(fnmatch.fnmatchcase(command, p) for p in onboarding.GUARDRAIL_ALLOW)


def test_init_cli_writes_the_claude_proposal_and_prints_the_guardrail_note(
        claude_and_codex, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex),
                      "--model", "claude=haiku", "--yes")
    assert code == 0, out
    assert "NOT by Docker confinement" in out and "harnesses.claude.confinement.image" in out
    doc = gy.load_file(gy.user_path())
    assert {role["harness"] for role in doc["roles"].values()} == {"claude"}
    assert doc["roles"]["reviewer"]["harness_mode"] == "default"
    # With an image in the file, running init again proposes the confined roles.
    text = gy.user_path().read_text().replace(
        "version: 1\n", "version: 1\nharnesses:\n  claude:\n    confinement: {image: img:1}\n", 1)
    gy.user_path().write_text(text)
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex), "--yes")
    assert code == 0, out
    doc = gy.load_file(gy.user_path())
    assert doc["roles"]["reviewer"]["write_policy"] == "no-edits"
    assert doc["harnesses"]["claude"]["confinement"]["image"] == "img:1"


def test_init_refuses_a_model_for_a_found_harness_no_role_uses(claude_and_codex, monkeypatch, capsys):
    """Codex is found, but every role is on Claude: its model would be dropped silently."""
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex),
                      "--model", "claude=haiku", "--model", "codex=gpt-x", "--yes")
    assert code == 2 and not gy.user_path().exists()
    assert "init.model_unused" in out and "codex" in out and "roles use: claude" in out


@pytest.mark.parametrize("marker, check", [
    ("pyproject.toml", "pytest -q"), ("package.json", "npm test"), ("Cargo.toml", "cargo test"),
    ("go.mod", "go test ./..."), ("Gemfile", "bundle exec rake test"),
])
def test_each_marker_proposes_its_check_and_nothing_runs(tmp_path, monkeypatch, marker, check):
    ws = _repo(tmp_path / "ws")
    (ws / marker).write_text("")

    def no_run(*_a, **_k):
        raise AssertionError("a proposal must not run anything")

    monkeypatch.setattr(subprocess, "run", no_run)
    monkeypatch.setattr(subprocess, "Popen", no_run)
    doc, lines = onboarding.project_proposal(ws)
    assert doc["checks"] == [{"run": check}] and marker.lower() in lines[0].lower()


def test_init_project_writes_the_file_and_its_trust_together(tmp_path, monkeypatch, capsys):
    import sys

    ws = _repo(tmp_path / "ws")
    (ws / "pyproject.toml").write_text("")
    code, out = _main(monkeypatch, capsys, "init", "--project", "--workspace", str(ws))
    assert code == 2 and "not written" in out and not (ws / "garuda.yaml").exists()
    assert "config.trust_requires_terminal" in out
    code, out = _main(monkeypatch, capsys, "init", "--project", "--yes", "--workspace", str(ws))
    assert code == 2 and not (ws / "garuda.yaml").exists()  # --yes cannot create trust

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_a: "y")
    code, out = _main(monkeypatch, capsys, "init", "--project", "--workspace", str(ws))
    assert code == 0 and "wrote and trusted" in out
    resolved = gy.load_effective(ws)
    assert resolved.config["checks"] == [{"run": "pytest -q"}] and resolved.withheld == []
    assert pt.is_trusted(pt.read_project_file(ws))


def test_config_show_prints_values_and_their_sources(tmp_path, monkeypatch, capsys):
    ws = _repo(tmp_path / "ws")
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nroles: {coder: {harness: native}}\n")
    (ws / "garuda.yaml").write_text("version: 1\nchecks: [make test]\n")
    code, out = _main(monkeypatch, capsys, "config", "show", "--workspace", str(ws))
    assert code == 0
    assert "# roles.coder: user-config" in out
    assert "# withheld until trusted: checks[0]" in out


def test_doctor_refuses_an_unknown_runtime_like_run(two_harnesses):
    """#777: an unknown `--runtime` is an error, not silently ignored."""
    report = onboarding.doctor_report(two_harnesses, runtimes=["nosuch", "fakeb"],
                                      login_run=lambda argv, t: (0, "Logged in"))
    unknown = [d for d in report if d.code == "harness.unknown"]
    assert len(unknown) == 1 and unknown[0].level == "error"
    assert unknown[0].message == "runtime selection refused: unknown runtime 'nosuch'"
    assert "fakea" in unknown[0].fix and "fakeb" in unknown[0].fix
    assert "harness.ok" in _codes(report)  # the known one is still checked


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_doctor_cli_exits_nonzero_for_an_unknown_runtime(two_harnesses, monkeypatch, capsys,
                                                       json_output):
    argv = ["doctor", "--workspace", str(two_harnesses), "--runtime", "nosuch"]
    code, out = _main(monkeypatch, capsys, *argv, *(["--json"] if json_output else []))
    assert code == 1 and "unknown runtime 'nosuch'" in out
    if json_output:
        [item] = [d for d in json.loads(out) if d["code"] == "harness.unknown"]
        assert item["level"] == "error" and "fakea" in item["fix"]
    else:
        assert "harness.unknown" in out


def test_init_declined_in_a_terminal_still_exits_zero(two_harnesses, monkeypatch, capsys):
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda *_a: "n")
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(two_harnesses),
                      "--model", "fakea=m-exact")
    assert code == 0 and "not written" in out and not gy.user_path().exists()


@pytest.mark.parametrize("value", ["fakea", "fakea=", "=m", "  =m"])
def test_init_refuses_a_malformed_model_as_a_usage_error(two_harnesses, monkeypatch, capsys, value):
    """`--model fakea` (no `=`) used to be dropped silently."""
    from garuda.interfaces.main import build_parser

    with pytest.raises(SystemExit) as stop:
        build_parser().parse_args(["init", "--model", value])
    assert stop.value.code == 2
    assert "must be HARNESS=ID" in capsys.readouterr().err


def test_init_refuses_a_model_for_a_harness_it_did_not_find(two_harnesses, monkeypatch, capsys):
    """A typo'd harness used to be ignored, writing roles on the harness default."""
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(two_harnesses),
                      "--model", "fakx=m-exact", "--yes")
    assert code == 2 and not gy.user_path().exists()
    assert "init.model_unused" in out and "fakx" in out and "fakea, fakeb" in out


def test_init_names_the_next_step_and_the_roles_that_need_confinement(
        two_harnesses, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(two_harnesses), "--yes")
    assert code == 0
    assert "next: `garuda doctor`" in out
    # scout, planner and reviewer are no-edits roles on an ACP harness: they are
    # refused at launch without a confinement image, so init says so first.
    assert ("note: scout, planner, reviewer are no-edits roles; on fakea they run only with a "
            "Docker confinement image (harnesses.fakea.confinement.image)") in out


def test_doctor_reports_the_read_only_tier_only_when_the_setting_is_used(two_harnesses):
    """#1137: `garuda doctor` names the tier a harness that sets
    readonly_without_docker would use; without the setting nothing new appears."""
    login = lambda argv, t: (0, "Logged in")  # noqa: E731
    gy.user_path().write_text("version: 1\nroles: {coder: {harness: fakea}}\n")
    report = onboarding.doctor_report(two_harnesses, login_run=login)
    assert not [d for d in report if d.code.startswith("readonly.")]

    gy.user_path().write_text(
        "version: 1\nroles: {coder: {harness: fakea}}\n"
        "harnesses:\n  claude: {readonly_without_docker: copy}\n"
        "  codex: {readonly_without_docker: copy, confinement: {image: 'x:1'}}\n")
    report = onboarding.doctor_report(two_harnesses, login_run=login)
    tiers = {d.code: d for d in report if d.code.startswith("readonly.")}
    assert set(tiers) == {"readonly.separated", "readonly.docker"}
    assert tiers["readonly.separated"].message.startswith("claude:")
    assert "not confined" in tiers["readonly.separated"].message
    assert tiers["readonly.docker"].message.startswith("codex:")
