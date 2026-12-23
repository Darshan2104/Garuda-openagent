"""`garuda init --flows`: every role and opt-in setting a packaged flow needs (#1173).

Nothing here starts a model session: a flow run is followed only until its first
launch, which a stub launcher refuses.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.flows import orchestrate, packaged
from garuda.interfaces import onboarding

ALL = list(packaged.FLOWS)
#: The refusals the proposal exists to prevent.
REFUSALS = ("flow.missing_roles", "flow.signoff_disabled", "flow.parallel_edits_disabled",
            "flow.orchestrate_disabled", "flow.review_not_independent", "flow.delegate_role_unsupported", "config.")
#: Without a confinement image, a parallel member (permissions: readonly) is refused
#: before any session; init says so.
NEEDS_IMAGE = {"dual-review", "team-build"}


@pytest.fixture(autouse=True)
def orchestrate_on():
    """The settings.yaml switch the packaged ``orchestrate`` flow needs; init never writes
    it (#1241, ``tests/test_packaged_orchestrate.py``)."""
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("flows:\n  orchestrate: true\n")


def _main(monkeypatch, capsys, *argv):
    from tests.test_runtime_cli import _main as main

    return main(monkeypatch, capsys, *argv)


def _bin(tmp_path, monkeypatch, *names) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in names:
        path = bin_dir / name
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    # Only these fakes and the system tools: an installed harness must not count.
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")


def _repo(path: Path) -> Path:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    path.mkdir()
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True, env=env)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "base"], check=True,
                   capture_output=True, env=env)
    return path


@pytest.fixture
def claude_and_codex(tmp_path, monkeypatch):
    _bin(tmp_path, monkeypatch, "claude-agent-acp", "codex-acp")
    return _repo(tmp_path / "ws")


@pytest.fixture
def claude_only(tmp_path, monkeypatch):
    _bin(tmp_path, monkeypatch, "claude-agent-acp")
    return _repo(tmp_path / "ws")


@pytest.fixture
def codex_only(tmp_path, monkeypatch):
    _bin(tmp_path, monkeypatch, "codex-acp")
    return _repo(tmp_path / "ws")


def _with_image(*harnesses):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nharnesses:\n" + "".join(
        f"  {h}:\n    confinement: {{image: img-{h}:1}}\n" for h in harnesses))


def _init(monkeypatch, capsys, ws, flows, *extra):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(ws), "--flows", flows,
                      *extra, "--yes")
    assert code == 0, out
    return gy.load_file(gy.user_path()), out


def _independent(doc: dict, flows) -> None:
    """Every required review of ``flows``: the reviewer's harness and model differ from
    each reviewed role's (``flow.review_not_independent`` otherwise)."""
    roles = doc["roles"]

    def ident(name):
        return roles[name]["harness"], roles[name].get("model_id")

    for name in flows:
        steps = packaged.FLOWS[name]["steps"]
        for step in steps:
            if not step.get("review"):
                continue
            spec = step.get("delegate") or {}
            for reviewed in ([step["role"]] if "role" in step
                             else orchestrate.step_roles(step) if "orchestrate" in step
                             else [spec["lead"], spec["worker"]]):
                assert ident(steps[-1]["role"]) != ident(reviewed), (name, reviewed)


def _first_launch(monkeypatch, capsys, ws, flow):
    """Run ``garuda flow run FLOW`` until its first launch, which is refused, and
    return the launched step ids and the output. No model session starts."""
    from garuda.workspace import confined_acp

    launches = []

    class Stop(Exception):
        pass

    async def launcher(launch):
        launches.append(launch.step_id)
        raise Stop("the test stops at the first launch")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    # A parallel group proves its members' Docker image before launching them.
    monkeypatch.setattr(confined_acp, "preflight", lambda *a, **k: None)
    try:
        _, out = _main(monkeypatch, capsys, "flow", "run", flow, "-t", "x", "--workspace", str(ws))
    except Stop:
        captured = capsys.readouterr()
        out = captured.out + captured.err
    return launches, out


def _accepted(monkeypatch, capsys, ws, flow, init_out: str) -> bool:
    """``config check`` passes and ``flow run`` gets past every role, setting and
    independence preflight. Returns whether it reached a launch; when it did not, the
    one stop is a read-only role without a confinement image, which init named."""
    code, out = _main(monkeypatch, capsys, "config", "check", "--workspace", str(ws))
    assert code == 0, out
    launches, out = _first_launch(monkeypatch, capsys, ws, flow)
    assert not any(refusal in out for refusal in REFUSALS), out
    if not launches:
        assert "workspace.readonly_unenforced" in out, out
        assert "which needs a Docker confinement image" in init_out
    return bool(launches)


@pytest.mark.parametrize("flow", ALL)
def test_init_flows_proposes_what_each_packaged_flow_needs(claude_and_codex, monkeypatch, capsys,
                                                           flow):
    doc, out = _init(monkeypatch, capsys, claude_and_codex, flow)
    assert not packaged.missing_roles(packaged.FLOWS[flow], gy.resolve(doc, None))
    assert set(packaged.needed_settings(packaged.FLOWS[flow], None)) - packaged.SETTINGS_YAML == {
        f"approvals.{key}" for key in doc.get("approvals", {})}
    _independent(doc, [flow])
    # reviewed-plan's planner moves to Codex, read-only there: it needs Codex's image.
    stops = NEEDS_IMAGE | {"reviewed-plan"}
    assert _accepted(monkeypatch, capsys, claude_and_codex, flow, out) is (flow not in stops)


@pytest.mark.parametrize("flow", ALL)
def test_init_flows_with_a_confinement_image_runs_each_flow_confined(claude_and_codex, monkeypatch,
                                                                     capsys, flow):
    _with_image("claude", "codex")
    doc, out = _init(monkeypatch, capsys, claude_and_codex, flow)
    assert "flows" not in doc  # the packaged flows run confined
    _independent(doc, [flow])
    assert _accepted(monkeypatch, capsys, claude_and_codex, flow, out)


@pytest.mark.parametrize("flow", ALL)
def test_init_flows_with_two_models_keeps_every_role_on_claude(claude_only, monkeypatch, capsys,
                                                               flow):
    doc, out = _init(monkeypatch, capsys, claude_only, flow, "--model", "claude=sonnet",
                     *(["--model", "claude=opus"] if packaged.FLOWS[flow]["steps"][-1].get("role")
                       == "reviewer" else []))
    assert {role["harness"] for role in doc["roles"].values()} == {"claude"}
    _independent(doc, [flow])
    assert _accepted(monkeypatch, capsys, claude_only, flow, out) is (flow not in NEEDS_IMAGE)


@pytest.mark.parametrize("image", [False, True])
def test_init_flows_all_proposes_every_role_and_setting(claude_and_codex, monkeypatch, capsys,
                                                        image):
    if image:
        _with_image("claude", "codex")
    doc, out = _init(monkeypatch, capsys, claude_and_codex, "all")
    assert set(doc["roles"]) == {"scout", "planner", "coder", "reviewer", "lead", "researcher",
                                 "citer", "second-reviewer", "qa"}
    assert doc["approvals"] == {"signoff_steps": True, "parallel_edits": True}
    for role in ("lead", "researcher", "citer"):  # research runs claude roles only
        assert doc["roles"][role]["harness"] == "claude"
    for role in ("second-reviewer", "qa"):  # parallel members
        assert doc["roles"][role]["permissions"] == "readonly"
    _independent(doc, ALL)
    # research pins lead to Claude, so the reviewer moves to Codex, read-only there.
    launched = {flow for flow in ALL if _accepted(monkeypatch, capsys, claude_and_codex, flow, out)}
    assert launched == (set(ALL) if image else {"plan-only", "research"})


def test_split_build_review_reviewer_is_independent_of_lead_and_coder(claude_and_codex,
                                                                      monkeypatch, capsys):
    doc, out = _init(monkeypatch, capsys, claude_and_codex, "split-build-review")
    roles = doc["roles"]
    assert roles["reviewer"]["harness"] == "claude"
    assert roles["lead"]["harness"] == roles["coder"]["harness"] == "codex"
    assert "independent review: reviewer runs as claude (its default model); lead as codex" in out
    assert doc["approvals"] == {"parallel_edits": True}
    text = gy.user_path().read_text()
    assert ("approvals:\n  # Turns on parallel editing: split-build-review's lead splits the task"
            in text)
    assert "signoff_steps" not in text


def test_gated_build_turns_on_signoff_steps_with_a_comment(claude_and_codex, monkeypatch, capsys):
    doc, out = _init(monkeypatch, capsys, claude_and_codex, "gated-build")
    assert doc["approvals"] == {"signoff_steps": True}
    text = gy.user_path().read_text()
    assert "  # Turns on sign-off steps: gated-build stops after the plan" in text
    assert "setting approvals.signoff_steps: true (for gated-build)" in out
    assert "gated-build" in doc["flows"]  # its copy is valid now the setting is on


def test_a_second_model_for_one_harness_is_the_reviewers(claude_only, monkeypatch, capsys):
    doc, out = _init(monkeypatch, capsys, claude_only, "split-build-review,research",
                     "--model", "claude=sonnet", "--model", "claude=opus")
    assert {r["harness"] for r in doc["roles"].values()} == {"claude"}
    assert doc["roles"]["reviewer"]["model_id"] == "opus"
    assert {r["model_id"] for n, r in doc["roles"].items() if n != "reviewer"} == {"sonnet"}
    _independent(doc, ["split-build-review"])
    assert _accepted(monkeypatch, capsys, claude_only, "split-build-review", out)


def test_one_harness_and_one_model_says_so_and_only_hints_the_waiver(claude_only, monkeypatch,
                                                                     capsys):
    doc, out = _init(monkeypatch, capsys, claude_only, "pair,split-build-review")
    assert "NOT INDEPENDENT: only one harness (claude) and one model were found" in out
    text = gy.user_path().read_text()
    hint = [line for line in text.splitlines() if "independent: false" in line]
    assert hint and all(line.startswith("#") for line in hint)
    assert "flows.pair.steps[0] (build): review: {by: reviewer, max_rounds: 2, independent: false}" \
        in text
    # Nothing is waived: the run refuses plainly before any session.
    assert all(step.get("review", {}).get("independent", True)
               for flow in doc["flows"].values() for step in flow["steps"])
    launches, out = _first_launch(monkeypatch, capsys, claude_only, "pair")
    assert "flow.review_not_independent" in out and launches == []


def test_an_unknown_flow_name_lists_the_valid_ones(claude_and_codex, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex),
                      "--flows", "pair,nope", "--yes")
    assert code == 2 and not gy.user_path().exists()
    assert "init.flows_unknown: --flows names nope, which is not a packaged flow" in out
    assert f"valid: {', '.join(ALL)}, or all" in out


def test_research_without_claude_is_refused(codex_only, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(codex_only),
                      "--flows", "research", "--yes")
    assert code == 2 and not gy.user_path().exists()
    assert "init.flow_unsupported: research runs its lead, researcher and citer only as claude" \
        in out


def test_flows_does_not_apply_to_the_project_file(claude_and_codex, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex),
                      "--project", "--flows", "gated-build")
    assert code == 2 and "init.flows_project" in out
    assert not (claude_and_codex / "garuda.yaml").exists()


def test_an_unused_second_model_is_refused(claude_only, monkeypatch, capsys):
    """plan-only has no review, so the reviewer's second model would be dropped silently."""
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_only), "--flows",
                      "plan-only", "--model", "claude=a", "--model", "claude=b", "--yes")
    assert code == 2 and "init.model_unused" in out and "claude=b" in out
    assert not gy.user_path().exists()


def test_init_without_flows_is_unchanged(claude_and_codex, monkeypatch, capsys):
    """No --flows: the same proposal and output as before it existed; --flows only adds."""
    from garuda.agents.setup import prepare_runtime_catalog

    catalog = prepare_runtime_catalog(str(claude_and_codex))
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(claude_and_codex),
                      "--model", "claude=haiku")
    doc, lines = onboarding.init_proposal(catalog, models={"claude": "haiku"})
    assert out == (f"[garuda] proposed {gy.user_path()}:\n"
                   + "".join(f"  {line}\n" for line in lines) + gy.dump(doc)
                   + "Error: init.requires_confirmation: not written; no terminal to confirm in. "
                   "Pass --yes to write it without asking\n")
    assert set(doc["roles"]) == {"scout", "planner", "coder", "reviewer"}
    assert set(doc["flows"]) == {"plan-only", "pair", "plan-build-review",
                                 "scout-plan-build-review", "reviewed-plan"}
    assert "approvals" not in doc
    added, _, _ = onboarding.flows_proposal(catalog, ["plan-only"], models={"claude": ["haiku"]})
    assert added == doc
