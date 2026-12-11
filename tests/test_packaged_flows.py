"""Packaged flows and onboarding (#158, plan task C.6b)."""

import json
import os
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import artifacts as art
from garuda.flows import engine, packaged

ROLES = """\
version: 1
roles:
  scout: {harness: fakea, write_policy: no-edits}
  planner: {harness: fakea, write_policy: no-edits}
  coder: {harness: fakea}
  reviewer: {harness: fakeb, write_policy: no-edits}
"""

@pytest.fixture
def repo(tmp_path):
    import os
    import subprocess

    path = tmp_path / "repo"
    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True, env=env)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True, capture_output=True, env=env)
    subprocess.run(["git", "-C", str(path), "commit", "-qm", "base"], check=True,
                   capture_output=True, env=env)
    return path



@pytest.fixture
def harnesses(tmp_path, monkeypatch, fake_acp_confinement):
    from tests.test_runtime_cli import _install_shim, _on_path

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="artifacts")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text("runtimes:\n" + "".join(
        f"  - runtime_id: {rid}\n    kind: acp\n    command: [fake-acp-shim]\n"
        "    version: '1'\n    setup: shim\n" for rid in ("fakea", "fakeb")))
    gy.user_path().write_text(ROLES)
    fake_acp_confinement("fakea", "fakeb")


def _main(monkeypatch, capsys, *argv):
    from tests.test_runtime_cli import _main as main

    return main(monkeypatch, capsys, *argv)


RESEARCH_ROLES = """\
version: 1
roles:
  lead: {harness: claude, model_id: opus, permissions: smart}
  researcher: {harness: claude, model_id: sonnet, permissions: smart}
  citer: {harness: claude, model_id: sonnet, permissions: smart}
"""


def test_the_packaged_flows_validate_and_keep_readers_read_only():
    assert set(packaged.FLOWS) == {"plan-only", "pair", "plan-build-review", "research"}
    roles = gy.parse(gy.load_text(ROLES))
    research_roles = gy.parse(gy.load_text(RESEARCH_ROLES))
    for name, flow in packaged.FLOWS.items():
        defined = research_roles if name == "research" else roles
        gy.resolve(gy.parse({**defined, "flows": {name: flow}}), None)  # references resolve
        for step in flow["steps"]:
            if step.get("role") in ("scout", "planner", "reviewer"):
                assert step["write_policy"] == "no-edits", (name, step["id"])


#: The digests of the three earlier packaged flows: adding ``research`` changes none
#: of them (a checked flow binds its definition's digest, #818).
EARLIER_DIGESTS = {
    "plan-only": "648334a53094acafb55b6c686a1b47353a143c70723d2853acd75958a883c1a2",
    "pair": "c73516802af5b9f460ee47511f8ecd0d2aef2b882b84b41a5cddcdd2a5cd834c",
    "plan-build-review": "6c25ce295e591c1be41db2adcc30b2aafff56c45fdf0fff9c543454d9ccec24b",
}


def test_the_earlier_packaged_flows_and_previous_definitions_are_unchanged():
    from garuda.core.acceptance_records import digest

    assert {name: digest(packaged.FLOWS[name]) for name in EARLIER_DIGESTS} == EARLIER_DIGESTS
    assert set(packaged.PREVIOUS) == {"plan-build-review"}


def test_the_research_flow_is_one_delegate_step_with_a_citation_pass():
    flow = packaged.FLOWS["research"]
    # One step: the citation pass runs inside the delegate step, under its guardrail, not
    # as an ordinary step in the workspace.
    (research,) = flow["steps"]
    assert research == {"id": "research", "outputs": ["notes", "summary"],
                        "delegate": {"lead": "lead", "worker": "researcher", "citer": "citer",
                                     "max_workers": 4, "max_rounds": 2}}
    assert packaged.required_roles(flow) == ["lead", "researcher", "citer"]
    assert packaged.PREVIOUS.get("research") is None


def test_flow_list_shows_research_and_its_undefined_roles(repo, monkeypatch, capsys):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nroles: {lead: {harness: claude, permissions: smart}}\n")
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    (line,) = [row for row in out.splitlines() if row.split()[:1] == ["research"]]
    assert "packaged" in line and "undefined roles: researcher, citer" in line
    rows = {row["name"]: row for row in packaged.listing(gy.load_effective(repo))}
    assert rows["research"]["roles"] == ["lead", "researcher", "citer"]
    assert rows["research"]["missing_roles"] == ["researcher", "citer"]
    assert rows["research"]["steps"] == 1
    assert rows["research"]["description"] == (
        "A lead researcher delegates to parallel subagents, then a citation pass.")


def test_running_research_without_its_roles_refuses_before_anything_starts(
        repo, monkeypatch, capsys):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nroles: {coder: {harness: native}}\n")
    code, out = _main(monkeypatch, capsys, "flow", "run", "research", "-t", "x",
                      "--workspace", str(repo))
    assert code == 2 and "flow.missing_roles" in out, out
    assert "needs the roles lead, researcher, citer" in out
    assert SessionStore().list_sessions() == []


def test_config_show_flow_honours_json(repo, monkeypatch, capsys):
    """#1092: `config show --flow pair --json` printed the YAML flow."""
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "pair", "--json",
                      "--workspace", str(repo))
    assert code == 0, out
    shown = json.loads(out)
    assert shown["name"] == "pair" and shown["source"] == "package-default"
    assert {"coder", "reviewer"} <= set(shown["roles"])
    assert shown["flow"] == packaged.FLOWS["pair"]
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "nope", "--json",
                      "--workspace", str(repo))
    assert code == 2 and "flow.unknown" in out


def test_config_show_and_check_accept_the_research_flow(repo, monkeypatch, capsys):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(RESEARCH_ROLES)
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "research",
                      "--workspace", str(repo))
    assert code == 0, out
    assert "# flow research (package-default); roles it needs: lead, researcher, citer" in out
    copied = gy.load_text("version: 1\n" + out.split("\n", 1)[1])
    assert copied["flows"]["research"] == packaged.FLOWS["research"]
    code, out = _main(monkeypatch, capsys, "config", "check", "--workspace", str(repo))
    assert code == 0, out
    assert "Traceback" not in out


@pytest.mark.parametrize("name, steps", [
    ("plan-only", ["scout", "plan"]),
    ("pair", ["build", "review"]),
    ("plan-build-review", ["plan", "build", "review"]),
])
def test_each_packaged_flow_runs_against_fake_runtimes(
        repo, harnesses, tmp_path, monkeypatch, capsys, fake_acp_confinement, name, steps):
    from tests.test_runtime_cli import _hard_deadline, _install_shim

    confined_shim = _install_shim(tmp_path / "confined-bin", profile="artifacts",
                                  approval_kind="execute")
    fake_acp_confinement("fakea", "fakeb", command=str(confined_shim))
    with _hard_deadline(60):
        code, out = _main(monkeypatch, capsys, "flow", "run", name, "-t", "add a greeting",
                          "--workspace", str(repo))
    assert code == 0, out
    for step in steps:
        assert f"[garuda] {step} (attempt 1): done" in out
    if "review" in steps:
        assert "review_approved after 1 round(s) (a review, not verification)" in out
    store = SessionStore()
    (flow,) = [meta for meta in store.list_sessions() if meta.get("flow")]
    for receipt in engine.receipts(store, flow["session_id"]):
        meta = store.load_meta(receipt["session_id"])
        decisions = [value for key, value in meta.items() if key.startswith("approval:")]
        if receipt["step"] == "build":
            assert "confinement" not in meta and not decisions
        else:
            assert meta["confinement"]["kind"] == "docker"
            (decision,) = decisions
            assert (decision["tool_kind"], decision["outcome"], decision["reason"]) == (
                "execute", "allow", "confined-inspection")


def test_acp_artifacts_longer_than_the_stored_summary_reach_the_next_step(
        repo, harnesses, tmp_path, monkeypatch, capsys):
    shim = tmp_path / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace(' "$@"', ' --artifact-padding 5000 "$@"'))

    code, out = _main(monkeypatch, capsys, "flow", "run", "plan-only", "-t", "add a greeting",
                      "--workspace", str(repo))

    assert code == 0, out
    assert "[garuda] scout (attempt 1): done" in out and "[garuda] plan (attempt 1): done" in out


@pytest.mark.parametrize("role_fields, step_fields", [
    ({"permissions": "readonly"}, {}),
    ({"write_policy": "no-edits"}, {}),
    ({"agent": "readonly-reviewer"}, {}),
    ({}, {"write_policy": "no-edits"}),
    ({"fallback": [{"harness": "fakea"}]}, {"write_policy": "no-edits"}),
])
def test_missing_readonly_acp_image_stops_flow_before_any_launch(
        repo, harnesses, monkeypatch, capsys, role_fields, step_fields):
    definitions = repo / ".agent" / "agents"
    definitions.mkdir(parents=True)
    (definitions / "readonly-reviewer.yaml").write_text(
        "version: 1\npermissions: {mode: readonly}\n")
    config = gy.load_file(gy.user_path())
    del config["harnesses"]["fakeb"]["confinement"]
    config["roles"]["reviewer"] = {"harness": "fakeb", **role_fields}
    config["flows"] = {"check-readonly": {"steps": [
        {"id": "build", "role": "coder"},
        {"id": "review", "role": "reviewer", **step_fields},
    ]}}
    gy.user_path().write_text(gy.dump(config))

    code, out = _main(monkeypatch, capsys, "flow", "run", "check-readonly", "-t", "x",
                      "--workspace", str(repo))

    assert code == 3, out
    assert "Traceback" not in out
    assert "[garuda] flow stopped: workspace.readonly_unenforced: this harness has no confinement image" in out
    stopped = next(json.loads(line) for line in out.splitlines() if line.startswith('{"flow_session"'))
    store = SessionStore()
    (meta,) = store.list_sessions()
    assert stopped == {"flow_session": meta["session_id"], "state": "stopped",
                       "code": "workspace.readonly_unenforced"}
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == "workspace.readonly_unenforced"
    assert meta["flow_stop"]["step"] == "review"
    assert engine.journal(store, meta["session_id"]) == []


def test_acp_confinement_refusal_during_launch_settles_step_intent(repo, harnesses, monkeypatch, capsys):
    from garuda.workspace import confined_acp

    gy.user_path().write_text(ROLES.replace(
        "scout: {harness: fakea,", "scout: {harness: fakea, permissions: readonly,")
        + "harnesses:\n  fakea: {confinement: {image: test-image}}\n")

    def refuse(workspace, confinement):
        assert Path(workspace) == repo
        assert confinement.image == "test-image"
        raise confined_acp.ConfinementRefused("the confinement probe failed:\nDocker is not available")

    monkeypatch.setattr(confined_acp, "preflight", refuse)

    code, out = _main(monkeypatch, capsys, "flow", "run", "plan-only", "-t", "x",
                      "--workspace", str(repo))

    assert code == 3, out
    assert "Traceback" not in out
    assert ("[garuda] flow stopped: workspace.readonly_unenforced: "
            "the confinement probe failed: Docker is not available") in out
    store = SessionStore()
    (meta,) = store.list_sessions()
    flow_id = meta["session_id"]
    assert meta["flow_state"] == "stopped"
    (receipt,) = engine.receipts(store, flow_id)
    assert (receipt["step"], receipt["status"], receipt["stop"]["code"]) == (
        "scout", "stopped", "workspace.readonly_unenforced")
    assert engine.recover(store, flow_id) == []


def test_an_agent_that_ends_its_turn_fails_the_step_instead_of_interrupting_the_flow(
        repo, harnesses, tmp_path, monkeypatch, capsys):
    shim = tmp_path / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace("--profile artifacts", "--profile cancel-stop"))

    code, out = _main(monkeypatch, capsys, "flow", "run", "pair", "-t", "add a greeting",
                      "--workspace", str(repo))

    assert code == 3, out
    assert "flow.step_failed: step build did not complete: agent ended the turn cancelled" in out
    (flow,) = [m for m in SessionStore().list_sessions() if m.get("flow")]
    meta = SessionStore().load_meta(flow["session_id"])
    assert meta["flow_state"] == "stopped"
    assert [r["status"] for r in engine.receipts(SessionStore(), flow["session_id"])] == ["stopped"]


def test_a_missing_role_refuses_and_lists_what_the_flow_needs(repo, monkeypatch, capsys):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text("version: 1\nroles: {coder: {harness: native}}\n")
    code, out = _main(monkeypatch, capsys, "flow", "run", "pair", "-t", "x",
                      "--workspace", str(repo))
    assert code == 2 and "flow.missing_roles" in out
    assert "needs the roles coder, reviewer" in out and "define reviewer" in out
    assert SessionStore().list_sessions() == []


def test_your_flow_replaces_a_packaged_one(repo, harnesses, monkeypatch, capsys):
    gy.user_path().write_text(ROLES + "flows:\n  pair:\n    steps:\n"
                              "      - {id: solo, role: coder}\n")
    resolved = gy.load_effective(repo)
    flow, source = packaged.available(resolved)["pair"]
    assert source == gy.USER and [s["id"] for s in flow["steps"]] == ["solo"]
    code, out = _main(monkeypatch, capsys, "flow", "run", "pair", "-t", "x",
                      "--workspace", str(repo))
    assert code == 0 and "[garuda] solo (attempt 1): done" in out and "review" not in out


async def test_shared_flow_service_returns_recorded_review_and_state(repo, harnesses,
                                                                     monkeypatch):
    import sys

    from garuda.flows.engine import FlowStopped
    from garuda.flows.service import FlowExecutionService

    store = SessionStore()
    service = FlowExecutionService(store)
    with pytest.raises(FlowStopped, match="flow.check_request_invalid"):
        await service.run("pair", "x", str(repo), checks=["pytest -q"])
    with monkeypatch.context() as patch:
        patch.setattr(sys, "platform", "darwin")
        with pytest.raises(FlowStopped, match="flow.verification_unavailable"):
            await service.run("pair", "x", str(repo), checks=("true",))
    assert store.list_sessions() == []

    outcome = await service.run("pair", "add a greeting", str(repo))
    assert outcome.flow.completed
    assert [(r["step"], r["status"]) for r in outcome.flow.receipts] == [
        ("build", "done"), ("review", "done")]
    meta = store.load_meta(outcome.flow.flow_session)
    assert outcome.review == meta["review"]
    assert outcome.review["status"] == "review_approved"
    assert outcome.review["independence"]["policy"] == "required"
    assert outcome.state == meta["state"]
    assert outcome.state["verification"]["status"] == "unavailable"


def test_config_show_prints_a_flow_to_copy(repo, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "plan-build-review",
                      "--workspace", str(repo))
    assert code == 0
    assert "# flow plan-build-review (package-default); roles it needs: planner, coder, reviewer" \
        in out
    copied = gy.load_text("version: 1\n" + out.split("\n", 1)[1])
    assert copied["flows"]["plan-build-review"] == packaged.FLOWS["plan-build-review"]


def test_an_artifact_of_another_version_refuses(tmp_path):
    ref = art.store(tmp_path, type="plan", content="p", step="plan", session_id="s", attempt=1,
                    workspace_version="v")
    for version in (2, None):
        stale = art.ArtifactRef(**{**ref.to_dict(), "version": version})
        with pytest.raises(art.ArtifactError) as caught:
            art.load(tmp_path, stale, workspace_version="v")
        assert caught.value.code == "flow.input_version"


async def test_flow_service_uses_supplied_store_for_real_child_sessions(repo, harnesses, tmp_path):
    from garuda.flows.service import FlowExecutionService

    store = SessionStore(tmp_path / 'flow-store')
    outcome = await FlowExecutionService(store).run('plan-only', 'Inspect retry behavior', str(repo))
    assert outcome.flow.completed
    for receipt in outcome.flow.receipts:
        child = store.load_meta(receipt['session_id'])
        assert child['flow_step'] == {'flow_session': outcome.flow.flow_session,
                                      'step': receipt['step'], 'attempt': receipt['attempt']}
        assert child['project_id'] == store.load_meta(outcome.flow.flow_session)['project_id']
    assert SessionStore().list_sessions() == []


def _edits_unless_read_only(tmp_path, fake_acp_confinement):
    """Both the plain and the confined shim reach for an edit unless told read-only (#762)."""
    from tests.test_runtime_cli import _install_shim

    shim = tmp_path / "bin" / "fake-acp-shim"
    shim.write_text(shim.read_text().replace("--profile artifacts",
                                             "--profile edits-unless-read-only"))
    confined = _install_shim(tmp_path / "confined-bin", profile="edits-unless-read-only",
                             approval_kind="execute")
    fake_acp_confinement("fakea", "fakeb", command=str(confined))


def test_plan_only_completes_with_an_agent_that_edits_unless_told_read_only(
        repo, harnesses, tmp_path, monkeypatch, capsys, fake_acp_confinement):
    from tests.test_runtime_cli import _hard_deadline

    _edits_unless_read_only(tmp_path, fake_acp_confinement)
    with _hard_deadline(60):
        code, out = _main(monkeypatch, capsys, "flow", "run", "plan-only", "-t",
                          "Fix the failing test in a.txt", "--workspace", str(repo))

    assert code == 0, out
    assert "[garuda] scout (attempt 1): done" in out and "[garuda] plan (attempt 1): done" in out
    assert (repo / "a.txt").read_text() == "a\n"


def test_a_denied_edit_that_ends_a_read_only_step_says_the_agent_tried_to_edit(
        repo, harnesses, tmp_path, monkeypatch, capsys, fake_acp_confinement):
    """Without the instruction the agent edits; the stop code is unchanged, the cause clearer."""
    from tests.test_runtime_cli import _hard_deadline

    _edits_unless_read_only(tmp_path, fake_acp_confinement)
    monkeypatch.setattr(engine, "read_only_instruction", lambda outputs: "")
    with _hard_deadline(60):
        code, out = _main(monkeypatch, capsys, "flow", "run", "plan-only", "-t",
                          "Fix the failing test in a.txt", "--workspace", str(repo))

    assert code == 3, out
    assert "flow.step_failed: step scout did not complete: agent ended the turn cancelled " \
           "after Garuda denied: Edit files" in out
    assert "(the agent attempted to change files in a read-only step)" in out
    assert (repo / "a.txt").read_text() == "a\n"
