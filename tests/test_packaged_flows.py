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
    assert set(packaged.FLOWS) == {"plan-only", "pair", "plan-build-review", "research",
                                   "scout-plan-build-review", "reviewed-plan", "dual-review",
                                   "team-build", "gated-build", "split-build-review",
                                   "orchestrate"}
    # orchestrate needs the settings.yaml switch (#1241).
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  orchestrate: true\n")
    roles = gy.parse(gy.load_text(TEAM_ROLES))
    research_roles = gy.parse(gy.load_text(RESEARCH_ROLES))
    for name, flow in packaged.FLOWS.items():
        defined = research_roles if name == "research" else roles
        if name == "gated-build":  # its sign-off step needs the setting (#1142)
            defined = {**defined, "approvals": {"signoff_steps": True}}
        if name == "split-build-review":  # its edit delegate step needs the setting (#1136)
            defined = {**defined, "approvals": {"parallel_edits": True}}
        gy.resolve(gy.parse({**defined, "flows": {name: flow}}), None)  # references resolve
        for step in flow["steps"]:
            if step.get("role") in ("scout", "planner", "reviewer", "lead"):
                assert step["write_policy"] == "no-edits", (name, step["id"])
            if "parallel" in step:  # members run read-only on a snapshot
                assert set(step["parallel"]) <= {"reviewer", "second-reviewer", "qa"}


def test_the_added_packaged_flows_name_their_roles():
    """#1135: the roles each added flow needs, in step order."""
    assert {name: packaged.required_roles(packaged.FLOWS[name]) for name in TEAM_FLOWS} == {
        "scout-plan-build-review": ["scout", "planner", "coder", "reviewer"],
        "reviewed-plan": ["scout", "planner", "reviewer"],
        "dual-review": ["reviewer", "second-reviewer", "lead"],
        "team-build": ["planner", "coder", "qa", "second-reviewer", "reviewer"],
    }
    assert set(packaged.PREVIOUS) == {"plan-build-review"}


def test_flow_list_shows_the_added_flows_and_their_undefined_roles(
        repo, monkeypatch, capsys):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ROLES)
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    lines = {row.split()[0]: row for row in out.splitlines() if row.split()[:1]}
    for name in ("scout-plan-build-review", "reviewed-plan"):
        assert "packaged" in lines[name] and "undefined roles" not in lines[name]
    assert "undefined roles: second-reviewer, lead" in lines["dual-review"]
    assert "undefined roles: qa, second-reviewer" in lines["team-build"]


@pytest.mark.parametrize("name, needs", [
    ("dual-review", "reviewer, second-reviewer, lead"),
    ("team-build", "planner, coder, qa, second-reviewer, reviewer"),
])
def test_running_an_added_flow_without_its_roles_refuses_before_anything_starts(
        repo, monkeypatch, capsys, name, needs):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ROLES)
    code, out = _main(monkeypatch, capsys, "flow", "run", name, "-t", "x",
                      "--workspace", str(repo))
    assert code == 2 and "flow.missing_roles" in out, out
    assert f"needs the roles {needs}" in out
    assert SessionStore().list_sessions() == []


#: The digests of the three earlier packaged flows: adding ``research``, the flows
#: of #1135 and ``gated-build`` (#1142) changes none of them (a checked flow binds its
#: definition's digest, #818).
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


#: The roles the four flows added in #1135 need beyond ``ROLES``. A parallel
#: group's external members must be ``permissions: readonly`` roles, so the
#: reviewer that ``dual-review`` runs in parallel is one too.
TEAM_ROLES = ROLES.replace(
    "  reviewer: {harness: fakeb, write_policy: no-edits}\n",
    "  reviewer: {harness: fakeb, permissions: readonly}\n"
    "  second-reviewer: {harness: fakea, permissions: readonly}\n"
    "  qa: {harness: fakeb, permissions: readonly}\n"
    "  lead: {harness: fakea, write_policy: no-edits}\n")

#: Each added flow's steps that run once, as ``flow run`` prints them, and its
#: parallel groups.
TEAM_FLOWS = {
    "scout-plan-build-review": (["scout", "plan", "build", "review"], []),
    "reviewed-plan": (["scout", "plan", "review"], []),
    "dual-review": (["merge"], ["reviews"]),
    "team-build": (["plan", "build", "fix", "review"], ["audit"]),
}


@pytest.mark.parametrize("name", sorted(TEAM_FLOWS))
def test_each_added_packaged_flow_runs_against_fake_runtimes(
        repo, harnesses, tmp_path, monkeypatch, capsys, fake_acp_confinement, name):
    """#1135: every added flow runs to its end by name, its readers confined."""
    from tests.test_runtime_cli import _hard_deadline, _install_shim

    gy.user_path().write_text(TEAM_ROLES)
    confined_shim = _install_shim(tmp_path / "confined-bin", profile="artifacts",
                                  approval_kind="execute")
    fake_acp_confinement("fakea", "fakeb", command=str(confined_shim))
    with _hard_deadline(90):
        code, out = _main(monkeypatch, capsys, "flow", "run", name, "-t", "add a greeting",
                          "--workspace", str(repo))
    assert code == 0, out
    steps, groups = TEAM_FLOWS[name]
    for step in steps:
        assert f"[garuda] {step} (attempt 1): done" in out, out
    reviewed = any(step.get("review") for step in packaged.FLOWS[name]["steps"])
    if reviewed:
        assert "review_approved after 1 round(s) (a review, not verification)" in out
    store = SessionStore()
    (flow,) = [meta for meta in store.list_sessions() if meta.get("flow")]
    meta = store.load_meta(flow["session_id"])
    assert meta["flow_state"] == "completed"
    if reviewed:
        assert meta["review"]["status"] == "review_approved"
        assert meta["review"]["independence"]["decision"] == "independent"
    rows = engine.receipts(store, flow["session_id"])
    assert [r["step"] for r in rows] == [s["id"] for s in packaged.FLOWS[name]["steps"]]
    assert all(r["status"] == "done" for r in rows)
    writers = {s["id"] for s in packaged.FLOWS[name]["steps"] if s.get("role") == "coder"}
    for receipt in rows:
        if receipt["step"] in groups:
            sessions = [m["session_id"] for m in receipt["members"]]
            assert len(sessions) == 2 and len(receipt["outputs"]) == 2
        else:
            sessions = [receipt["session_id"]]
        for session in sessions:
            child = store.load_meta(session)
            if receipt["step"] in writers:
                assert "confinement" not in child
            else:
                assert child["confinement"]["kind"] == "docker", (receipt["step"], session)


#: Native roles for the scripted runs of the added flows: every model differs, so
#: each review is independent.
SCRIPTED_ROLES = {
    "scout": {"harness": "native", "model_id": "s/1", "write_policy": "no-edits"},
    "planner": {"harness": "native", "model_id": "p/1", "write_policy": "no-edits"},
    "coder": {"harness": "native", "model_id": "c/1"},
    "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"},
    "second-reviewer": {"harness": "native", "model_id": "r/2"},
    "qa": {"harness": "native", "model_id": "q/1"},
    "lead": {"harness": "native", "model_id": "l/1", "write_policy": "no-edits"},
}
CHANGES = "verdict: changes\nfindings:\n- [major] the plan misses the error path"
APPROVE = "verdict: approve\nfindings:\n- [nit] fine"


class Scripted:
    """A launcher that answers each step of an added flow; coders write a file."""

    def __init__(self, reviews=()):
        self.reviews = list(reviews)
        self.sequence, self.prompts, self.workspaces = [], {}, {}

    async def __call__(self, launch):
        import uuid

        from garuda.flows.engine import StepResult

        key = (launch.step_id, launch.attempt)
        self.sequence.append(key)
        self.prompts[key] = launch.prompt
        self.workspaces[key] = launch.workspace
        step, _, member = launch.step_id.partition(":")
        if step in ("build", "fix"):
            (Path(launch.workspace) / "greet.py").write_text(f"# {step} {launch.attempt}\n")
            kind, body = "patch", f"{step} patch {launch.attempt}"
        elif step == "review":
            kind, body = "review", self.reviews.pop(0)
        else:
            kind = {"scout": "notes", "plan": "plan", "reviews": "findings",
                    "audit": "findings", "merge": "summary"}[step]
            body = f"{member or step} {kind} {launch.attempt}"
        return StepResult(str(uuid.uuid4()), True,
                          f'done\n<garuda-artifact type="{kind}">\n{body}\n</garuda-artifact>')


def _scripted_runner(repo, name, launcher):
    from garuda.flows.engine import FlowRunner

    resolved = gy.resolve(gy.parse({"version": 1, "roles": SCRIPTED_ROLES,
                                    "flows": {name: packaged.FLOWS[name]}}), None)
    return FlowRunner(SessionStore(), repo, name, resolved.config["flows"][name], resolved,
                      task="add a greeting", launcher=launcher)


def _input(prompt, kind, source):
    """The body of the ``kind`` input from ``source`` in ``prompt``, or None."""
    head = f'<flow-input type="{kind}" from="{source}" fence="'
    if head not in prompt:
        return None
    marker = prompt.split(head, 1)[1][:16]
    return prompt.split(head + marker + '">\n', 1)[1].split(f'</flow-input fence="{marker}">')[0]


async def test_reviewed_plan_reruns_the_planner_until_the_reviewer_approves(repo):
    """#1135: a review loop on a read-only plan step; the workspace never changes."""
    script = Scripted([CHANGES, APPROVE])
    result = await _scripted_runner(repo, "reviewed-plan", script).run()

    assert result.completed, result.stopped
    assert script.sequence == [("scout", 1), ("plan", 1), ("review", 1), ("plan", 2),
                               ("review", 2)]
    assert "the plan misses the error path" in script.prompts[("plan", 2)]
    for attempt in (1, 2):
        prompt = script.prompts[("review", attempt)]
        assert _input(prompt, "notes", "scout") == "| scout notes 1\n"
        assert _input(prompt, "plan", "plan") == f"| plan plan {attempt}\n"
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_approved" and meta["review"]["rounds"] == 2
    assert meta["review"]["independence"]["decision"] == "independent"
    assert meta["review_packet"]["candidate"]["step"] == "plan"
    assert meta["review_packet"]["binding"]["enforced"] is True
    assert (repo / "a.txt").read_text() == "a\n" and not (repo / "greet.py").exists()


async def test_reviewed_plan_stops_when_the_reviewer_never_approves(repo):
    script = Scripted([CHANGES] * 3)
    result = await _scripted_runner(repo, "reviewed-plan", script).run()

    assert result.stopped.code == "flow.review_changes_requested"
    assert [key for key in script.sequence if key[0] == "plan"] == [
        ("plan", 1), ("plan", 2), ("plan", 3)]


async def test_dual_review_merges_both_reviewers_findings(repo):
    """#1135: two members review one snapshot of the workspace; the lead gets both."""
    (repo / "a.txt").write_text("a changed, not committed\n")
    script = Scripted()
    result = await _scripted_runner(repo, "dual-review", script).run()

    assert result.completed, result.stopped
    assert sorted(script.sequence) == [("merge", 1), ("reviews:reviewer", 1),
                                       ("reviews:second-reviewer", 1)]
    member_prompt = script.prompts[("reviews:reviewer", 1)]
    assert member_prompt == script.prompts[("reviews:second-reviewer", 1)]
    assert "add a greeting" in member_prompt and "This step is read-only" in member_prompt
    assert "<flow-input" not in member_prompt and 'type="findings"' in member_prompt
    snapshot = Path(script.workspaces[("reviews:reviewer", 1)])
    assert snapshot != repo and (snapshot / "a.txt").read_text() == "a changed, not committed\n"
    merge = script.prompts[("merge", 1)]
    assert _input(merge, "findings", "reviews-reviewer") == "| reviewer findings 1\n"
    assert _input(merge, "findings", "reviews-second-reviewer") == (
        "| second-reviewer findings 1\n")
    assert (repo / "a.txt").read_text() == "a changed, not committed\n"


async def test_team_build_fixes_the_audit_findings_and_reviews_the_fix(repo):
    """#1135: fix reads the plan, the patch and both findings; the reviewer gets fix's patch."""
    script = Scripted([APPROVE])
    result = await _scripted_runner(repo, "team-build", script).run()

    assert result.completed, result.stopped
    assert script.sequence[:2] == [("plan", 1), ("build", 1)]
    assert sorted(script.sequence[2:4]) == [("audit:qa", 1), ("audit:second-reviewer", 1)]
    assert script.sequence[4:] == [("fix", 1), ("review", 1)]
    audit = script.prompts[("audit:qa", 1)]
    assert audit == script.prompts[("audit:second-reviewer", 1)]
    assert _input(audit, "plan", "plan") == "| plan plan 1\n"
    assert _input(audit, "patch", "build") == "| build patch 1\n"
    assert Path(script.workspaces[("audit:qa", 1)]) != repo
    fix = script.prompts[("fix", 1)]
    assert _input(fix, "plan", "plan") == "| plan plan 1\n"
    assert _input(fix, "patch", "build") == "| build patch 1\n"
    assert _input(fix, "findings", "audit-qa") == "| qa findings 1\n"
    assert _input(fix, "findings", "audit-second-reviewer") == "| second-reviewer findings 1\n"
    review = script.prompts[("review", 1)]
    assert _input(review, "patch", "fix") == "| fix patch 1\n"
    assert _input(review, "patch", "build") is None
    assert _input(review, "plan", "plan") == "| plan plan 1\n"
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_approved" and meta["review"]["rounds"] == 1
    assert meta["review"]["independence"]["decision"] == "independent"
    assert meta["review_packet"]["candidate"]["step"] == "fix"
    assert (repo / "greet.py").read_text() == "# fix 1\n"


async def test_team_build_stops_when_the_final_reviewer_requests_changes(repo):
    """The fix runs once: a second fix would read the audit findings after the first
    fix moved the workspace on, which Garuda refuses (``flow.input_stale``, #820)."""
    script = Scripted([CHANGES])
    result = await _scripted_runner(repo, "team-build", script).run()

    assert result.stopped.code == "flow.review_changes_requested"
    assert script.sequence[4:] == [("fix", 1), ("review", 1)]
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_changes_requested"

    # Why it is not reviewed for more rounds: the second fix is refused its findings.
    flow = {**packaged.FLOWS["team-build"], "steps": [
        {**step, "review": {**step["review"], "max_rounds": 2}} if "review" in step else step
        for step in packaged.FLOWS["team-build"]["steps"]]}
    patched = Scripted([CHANGES])
    resolved = gy.resolve(gy.parse({"version": 1, "roles": SCRIPTED_ROLES,
                                    "flows": {"rounds": flow}}), None)
    from garuda.flows.engine import FlowRunner

    result = await FlowRunner(SessionStore(), repo, "rounds", resolved.config["flows"]["rounds"],
                              resolved, task="add a greeting", launcher=patched).run()
    assert result.stopped.code == "flow.input_stale"
    assert "findings from audit-qa" in str(result.stopped)
    assert patched.sequence[4:] == [("fix", 1), ("review", 1)]


# --- gated-build (#1142) ------------------------------------------------------------

#: ``ROLES`` with the setting a sign-off step needs.
GATED_ROLES = ROLES + "approvals:\n  signoff_steps: true\n"


def _stopped_line(out):
    return json.loads(next(line for line in out.splitlines()
                           if line.startswith('{"flow_session"')))


def _plan_digest(flow_id, attempt=1):
    receipt = next(r for r in engine.receipts(SessionStore(), flow_id)
                   if r["step"] == "plan" and r["attempt"] == attempt)
    return receipt["outputs"][0]["digest"]


def test_gated_build_is_plan_build_review_with_a_signoff_on_the_plan():
    flow = packaged.FLOWS["gated-build"]
    assert [step["id"] for step in flow["steps"]] == ["plan", "approve", "build", "review"]
    assert flow["steps"][1] == {"id": "approve", "signoff": {
        "artifact": "plan", "timeout_min": 1440, "max_rounds": 2}}
    assert packaged.required_roles(flow) == ["planner", "coder", "reviewer"]
    # A sign-off is never a review: the flow keeps its independent reviewer.
    assert flow["steps"][2]["review"] == {"by": "reviewer", "max_rounds": 2}
    assert flow["steps"][3]["role"] == "reviewer"
    assert flow["steps"][3]["write_policy"] == "no-edits"
    assert packaged.needed_settings(flow, None) == {"approvals.signoff_steps": False}
    on = gy.resolve(gy.parse(gy.load_text(GATED_ROLES)), None)
    assert packaged.needed_settings(flow, on) == {"approvals.signoff_steps": True}
    assert all(packaged.needed_settings(other, None) == {}
               for name, other in packaged.FLOWS.items()
               if name not in ("gated-build", "split-build-review", "orchestrate"))
    assert packaged.PREVIOUS.get("gated-build") is None


def test_gated_build_does_not_make_a_user_file_invalid_while_signoff_steps_are_off(
        repo, harnesses, monkeypatch, capsys):
    """The packaged flow's sign-off step is not part of the loaded configuration."""
    assert "signoff_steps" not in gy.user_path().read_text()  # off: its default
    resolved = gy.load_effective(repo)
    assert not gy.signoff_steps_enabled(resolved.config)
    assert "gated-build" not in resolved.config.get("flows", {})
    code, out = _main(monkeypatch, capsys, "config", "check", "--workspace", str(repo))
    assert code == 0, out
    assert "signoff" not in out and "Traceback" not in out
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "gated-build",
                      "--workspace", str(repo))
    assert code == 0, out
    assert "# flow gated-build (package-default); roles it needs: planner, coder, reviewer" in out
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "gated-build", "--json",
                      "--workspace", str(repo))
    assert code == 0, out
    assert json.loads(out)["flow"] == packaged.FLOWS["gated-build"]


@pytest.mark.parametrize("setting, shown", [(False, "off"), (True, "on")])
def test_flow_list_says_gated_build_needs_signoff_steps(repo, monkeypatch, capsys,
                                                        setting, shown):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(GATED_ROLES if setting else ROLES)
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    lines = {row.split()[0]: row for row in out.splitlines() if row.split()[:1]}
    assert lines["gated-build"].endswith(
        f"4 step(s)  roles: planner, coder, reviewer; needs approvals.signoff_steps: true "
        f"({shown})")
    assert all("approvals.signoff_steps" not in line
               for name, line in lines.items() if name != "gated-build")
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo), "--json")
    assert code == 0, out
    rows = {row["name"]: row for row in json.loads(out)}
    assert rows["gated-build"]["settings"] == {"approvals.signoff_steps": setting}
    assert rows["gated-build"]["missing_roles"] == []
    assert all("settings" not in row for name, row in rows.items()
               if name not in ("gated-build", "split-build-review", "orchestrate"))
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", "gated-build",
                      "--workspace", str(repo))
    assert code == 0, out
    # A copy in the user file resolves with the setting on and is refused with it off.
    copy = {**gy.load_text(gy.user_path().read_text()),
            "flows": {"gated-build": packaged.FLOWS["gated-build"]}}
    if setting:
        assert gy.resolve(gy.parse(copy), None).config["flows"]["gated-build"]
    else:
        with pytest.raises(gy.GarudaConfigError) as refused:
            gy.resolve(gy.parse(copy), None)
        assert refused.value.code == "config.signoff_disabled"


@pytest.mark.parametrize("isolation", [[], ["--isolation", "worktree"]])
def test_running_gated_build_while_signoff_steps_are_off_refuses_before_any_session(
        repo, monkeypatch, capsys, isolation):
    from garuda.flows import signoff

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ROLES)
    launches = []

    async def launcher(launch):
        launches.append(launch.step_id)
        raise AssertionError("a step was launched")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    code, out = _main(monkeypatch, capsys, "flow", "run", "gated-build", "-t", "x",
                      "--workspace", str(repo), *isolation)
    assert code == 2, out
    assert signoff.DISABLED_STOP in out and "approvals.signoff_steps: true" in out
    assert "Traceback" not in out
    # The plan step did not run first: no session, no launch, no quota.
    assert launches == []
    assert SessionStore().list_sessions() == []


def test_init_does_not_copy_gated_build():
    """A copy would make the proposed file invalid while signoff steps are off."""
    from garuda.interfaces import onboarding

    copies = onboarding._guardrail_flows()
    assert "gated-build" not in copies
    assert {"plan-only", "pair", "plan-build-review"} <= set(copies)
    gy.resolve(gy.parse({**gy.load_text(ROLES), "flows": copies}), None)


def test_a_dashboard_start_of_gated_build_refuses_with_the_signoff_refusal():
    from types import SimpleNamespace

    from garuda.flows import signoff
    from garuda.scenarios import authority

    flow = packaged.FLOWS["gated-build"]
    plan = SimpleNamespace(kind="flow", target="gated-build", checks=(), workspace="/w",
                           provenance={})
    context = SimpleNamespace(kind="flow", flow=flow, role_plans={})
    envelope = authority.flow_authority(plan, context, max_permission="smart",
                                        server_epoch="e", backend_available=True,
                                        approval_available=True)
    assert not envelope["can_start"]
    assert signoff.UNSUPPORTED_STOP in [b["code"] for b in envelope["diagnostics"]]


def test_gated_build_waits_for_a_signoff_then_builds_and_reviews_on_fake_runtimes(
        repo, harnesses, tmp_path, monkeypatch, capsys, fake_acp_confinement):
    """#1142 end to end through the CLI: run, sign off, resume."""
    from garuda.flows import signoff
    from tests.test_runtime_cli import _hard_deadline, _install_shim

    gy.user_path().write_text(gy.user_path().read_text() + "approvals:\n  signoff_steps: true\n")
    confined_shim = _install_shim(tmp_path / "confined-bin", profile="artifacts",
                                  approval_kind="execute")
    fake_acp_confinement("fakea", "fakeb", command=str(confined_shim))
    with _hard_deadline(60):
        code, out = _main(monkeypatch, capsys, "flow", "run", "gated-build", "-t",
                          "add a greeting", "--workspace", str(repo))
    assert code == 3, out
    stopped = _stopped_line(out)
    assert stopped["code"] == signoff.WAIT_STOP
    flow_id = stopped["flow_session"]
    assert "[garuda] plan (attempt 1): done" in out and "build (attempt" not in out
    store = SessionStore()
    assert [r["step"] for r in engine.receipts(store, flow_id)] == ["plan"]
    assert store.load_meta(flow_id)["flow_stop"]["step"] == "approve"
    plan = _plan_digest(flow_id)

    code, out = _main(monkeypatch, capsys, "flow", "signoff", "latest",
                      "--workspace", str(repo))
    assert code == 0, out
    assert f"--approve --digest {plan}" in out
    code, out = _main(monkeypatch, capsys, "flow", "signoff", "latest", "--approve",
                      "--digest", plan, "--workspace", str(repo))
    assert code == 0, out
    with _hard_deadline(60):
        code, out = _main(monkeypatch, capsys, "flow", "resume", "latest",
                          "--workspace", str(repo))
    assert code == 0, out
    assert "[garuda] build (attempt 1): done" in out
    assert "[garuda] review (attempt 1): done" in out
    assert "review_approved after 1 round(s) (a review, not verification)" in out
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["review"]["status"] == "review_approved"
    assert meta["review"]["independence"]["decision"] == "independent"
    assert [r["step"] for r in engine.receipts(store, flow_id)] == ["plan", "build", "review"]
    (record,) = signoff.decisions(store, flow_id)
    assert record["decision"] == "approved" and record["digest"] == plan


def test_a_gated_build_rejection_with_a_note_plans_again_and_asks_again(
        repo, monkeypatch, capsys):
    """The note reaches the second plan, which needs its own answer (#1142)."""
    import yaml

    from garuda.flows import signoff

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(yaml.safe_dump({"version": 1, "roles": SCRIPTED_ROLES,
                                              "approvals": {"signoff_steps": True}}))
    script = Scripted([APPROVE])
    monkeypatch.setattr("garuda.flows.launch.launch_step", script)
    code, out = _main(monkeypatch, capsys, "flow", "run", "gated-build", "-t", "add a greeting",
                      "--workspace", str(repo))
    assert code == 3, out
    flow_id = _stopped_line(out)["flow_session"]
    first = _plan_digest(flow_id)

    code, out = _main(monkeypatch, capsys, "flow", "signoff", flow_id, "--reject",
                      "--note", "Keep the old greeting working.")
    assert code == 0, out
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 3, out
    assert _stopped_line(out)["code"] == signoff.WAIT_STOP
    assert script.sequence == [("plan", 1), ("plan", 2)]
    assert "| Keep the old greeting working." in script.prompts[("plan", 2)]
    second = _plan_digest(flow_id, attempt=2)
    assert second != first
    meta = SessionStore().load_meta(flow_id)
    assert signoff.pending(SessionStore(), flow_id, meta)["digest"] == second

    # The first plan's digest no longer answers; the second plan needs its own answer.
    code, out = _main(monkeypatch, capsys, "flow", "signoff", flow_id, "--approve",
                      "--digest", first)
    assert code == 2 and "signoff.stale" in out
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 3 and _stopped_line(out)["code"] == signoff.WAIT_STOP
    assert script.sequence == [("plan", 1), ("plan", 2)]
    code, out = _main(monkeypatch, capsys, "flow", "signoff", flow_id, "--approve",
                      "--digest", second)
    assert code == 0, out
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    assert script.sequence == [("plan", 1), ("plan", 2), ("build", 1), ("review", 1)]
    assert _input(script.prompts[("build", 1)], "plan", "plan") == "| plan plan 2\n"
    meta = SessionStore().load_meta(flow_id)
    assert meta["flow_state"] == "completed"
    assert meta["review"]["status"] == "review_approved"


#: Every packaged flow on main before ``gated-build``, by digest (#1142): adding it
#: changes none of them.
BEFORE_GATED_BUILD = {
    **EARLIER_DIGESTS,
    "research": "8d491453f9cfd888e6fff23aa3d4f5591bad743ee2a001c29e0aee7047b3228d",
    "scout-plan-build-review": "914274b038c2569860f6a0c814ce163eed4730c1fe8aa0734578873e81b9c21e",
    "reviewed-plan": "f2fe8cba24856d0cef932f91cc1d995a7e6a5fd56012ac7d916645c55be53522",
    "dual-review": "2050a4c27b27d6e202532170cf7975fa74738b5b75a34e19581c63d160b7e30d",
    "team-build": "ce28a2de038d18454c10e1d7aad914440a966cf2e1afbe30a0b5d6af436ace58",
}


def test_adding_gated_build_changes_no_earlier_packaged_digest():
    from garuda.core.acceptance_records import digest

    assert {name: digest(packaged.FLOWS[name]) for name in BEFORE_GATED_BUILD} == (
        BEFORE_GATED_BUILD)
    assert set(packaged.FLOWS) == {*BEFORE_GATED_BUILD, "gated-build", "split-build-review",
                                   "orchestrate"}


# --- split-build-review (#1136) -----------------------------------------------------

#: ``ROLES`` with a ``lead`` that may lead an editing delegate step (not read-only).
SPLIT_ROLES = ROLES + "  lead: {harness: fakea, permissions: smart}\n"
#: ``SPLIT_ROLES`` with the setting a delegate step with ``mode: edit`` needs.
SPLIT_ON = SPLIT_ROLES + "approvals:\n  parallel_edits: true\n"


def test_split_build_review_is_an_edit_delegate_step_then_an_independent_reviewer():
    from garuda.scenarios.compile import _limits

    flow = packaged.FLOWS["split-build-review"]
    build, review = flow["steps"]
    # One fix round (#1136): each round reruns the lead and every worker.
    assert build == {"id": "build", "outputs": ["notes", "patch"],
                     "delegate": {"mode": "edit", "lead": "lead", "worker": "coder",
                                  "max_workers": 3, "max_rounds": 1},
                     "review": {"by": "reviewer", "max_rounds": 1}}
    # (3 workers + 4 lead sessions) x 2 rounds + 1 more review + the reviewer step.
    assert _limits(flow)["max_role_invocations"] == 7 * 2 + 1 + 1
    assert _limits(flow)["review_pairs"] == 2
    # Directly after the delegate step: a read-only step may not read a patch from
    # before the workspace moved on (flow.input_stale).
    assert review == {"id": "review", "role": "reviewer", "write_policy": "no-edits",
                      "inputs": ["patch"], "outputs": ["review"]}
    assert packaged.required_roles(flow) == ["lead", "coder", "reviewer"]
    assert packaged.needed_settings(flow, None) == {"approvals.parallel_edits": False}
    on = gy.resolve(gy.parse(gy.load_text(SPLIT_ON)), None)
    assert packaged.needed_settings(flow, on) == {"approvals.parallel_edits": True}
    assert packaged.PREVIOUS.get("split-build-review") is None
    # A copy in a user file resolves with the setting on and is refused with it off.
    copy = {**gy.load_text(SPLIT_ROLES), "flows": {"split-build-review": flow}}
    resolved = gy.resolve(gy.parse({**copy, "approvals": {"parallel_edits": True}}), None)
    assert resolved.config["flows"]["split-build-review"] == flow
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(copy), None)
    assert refused.value.code == "config.parallel_edits_disabled"


def test_a_flow_that_needs_both_settings_reports_both():
    flow = {"steps": [*packaged.FLOWS["gated-build"]["steps"][:2],
                      packaged.FLOWS["split-build-review"]["steps"][0]]}
    assert packaged.needed_settings(flow, None) == {"approvals.signoff_steps": False,
                                                    "approvals.parallel_edits": False}
    both = gy.resolve(gy.parse({"version": 1, "approvals": {
        "signoff_steps": True, "parallel_edits": True}}), None)
    assert packaged.needed_settings(flow, both) == {"approvals.signoff_steps": True,
                                                    "approvals.parallel_edits": True}


@pytest.mark.parametrize("setting, shown", [(False, "off"), (True, "on")])
def test_flow_list_says_split_build_review_needs_parallel_edits(repo, monkeypatch, capsys,
                                                                setting, shown):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(SPLIT_ON if setting else SPLIT_ROLES)
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    lines = {row.split()[0]: row for row in out.splitlines() if row.split()[:1]}
    assert lines["split-build-review"].endswith(
        f"2 step(s)  roles: lead, coder, reviewer; needs approvals.parallel_edits: true "
        f"({shown})")
    assert all("approvals.parallel_edits" not in line
               for name, line in lines.items() if name != "split-build-review")
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo), "--json")
    assert code == 0, out
    rows = {row["name"]: row for row in json.loads(out)}
    assert rows["split-build-review"]["settings"] == {"approvals.parallel_edits": setting}
    assert rows["split-build-review"]["missing_roles"] == []
    # Without a lead role the line names it, then the setting.
    gy.user_path().write_text(ROLES)
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    (line,) = [row for row in out.splitlines() if row.split()[:1] == ["split-build-review"]]
    assert line.endswith("; undefined roles: lead; needs approvals.parallel_edits: true (off)")


@pytest.mark.parametrize("isolation", [[], ["--isolation", "worktree"]])
def test_running_split_build_review_while_parallel_edits_are_off_refuses_before_any_session(
        repo, monkeypatch, capsys, isolation):
    from garuda.flows import delegate_edit

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(SPLIT_ROLES)
    launches = []

    async def launcher(launch):
        launches.append(launch.step_id)
        raise AssertionError("a step was launched")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    code, out = _main(monkeypatch, capsys, "flow", "run", "split-build-review", "-t", "x",
                      "--workspace", str(repo), *isolation)
    assert code == 2, out
    assert delegate_edit.DISABLED_STOP in out and "approvals.parallel_edits: true" in out
    assert "Traceback" not in out
    assert launches == []
    assert SessionStore().list_sessions() == []


def test_a_checked_run_of_split_build_review_refuses_with_the_delegate_refusal(
        repo, monkeypatch, capsys):
    """A delegate step never runs checked: a typed refusal before any session. Off
    Linux a checked run is refused earlier (owned flow checks need the Linux
    supervisor), which is a typed refusal too."""
    import sys

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(SPLIT_ON)
    launches = []

    async def launcher(launch):
        launches.append(launch.step_id)
        raise AssertionError("a step was launched")

    monkeypatch.setattr("garuda.flows.launch.launch_step", launcher)
    code, out = _main(monkeypatch, capsys, "flow", "run", "split-build-review", "-t", "x",
                      "--check", "true", "--workspace", str(repo))
    assert code == 2, out
    assert "Traceback" not in out
    if sys.platform == "linux":
        assert engine.DELEGATE_OWNED_STOP in out
    else:
        assert "flow.verification_unavailable" in out and engine.DELEGATE_OWNED_STOP not in out
    assert launches == []
    assert SessionStore().list_sessions() == []


def test_a_dashboard_start_of_split_build_review_refuses_with_the_delegate_refusal():
    from types import SimpleNamespace

    from garuda.scenarios import authority

    flow = packaged.FLOWS["split-build-review"]
    plan = SimpleNamespace(kind="flow", target="split-build-review", checks=(), workspace="/w",
                           provenance={})
    context = SimpleNamespace(kind="flow", flow=flow, role_plans={})
    envelope = authority.flow_authority(plan, context, max_permission="smart",
                                        server_epoch="e", backend_available=True,
                                        approval_available=True)
    assert not envelope["can_start"]
    refusal = next(b for b in envelope["diagnostics"] if b["code"] == engine.DELEGATE_OWNED_STOP)
    assert "garuda flow run split-build-review" in json.dumps(refusal)


#: Roles for running ``split-build-review`` on the scripted launcher: the reviewer is
#: independent of both the lead and the worker.
SPLIT_SCRIPTED = {"lead": {"harness": "claude", "permissions": "smart"},
                  "coder": {"harness": "codex", "permissions": "auto"},
                  "reviewer": {"harness": "native", "model_id": "r/1",
                               "write_policy": "no-edits"}}


def _split_runner(repo, launcher, roles=None, harnesses=None):
    from garuda.flows.engine import FlowRunner

    name = "split-build-review"
    config = {"version": 1, "approvals": {"parallel_edits": True},
              "roles": roles or SPLIT_SCRIPTED}
    if harnesses:
        config["harnesses"] = harnesses
    resolved = gy.resolve(gy.parse(config), None)
    return FlowRunner(SessionStore(), repo, name, packaged.FLOWS[name], resolved,
                      task="Change api and web", launcher=launcher)


def _split_script(repo, reviews):
    """Round 1: two workers change api and web. Round 2 (after a request for
    changes): the lead plans one api task, whose worker builds on round 1's file."""
    from tests.test_flow_delegate import Script, _block, _git, _ok
    from tests.test_flow_delegate_edit import _task, _tasks

    for rel in ("src/api/a.py", "src/web/b.py"):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(f"{rel}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "two areas")
    reviews = list(reviews)

    async def lead(launch):
        if launch.attempt == 1:
            return _ok(_tasks(_task("api", ["src/api"]), _task("web", ["src/web"])))
        return _ok(_tasks(_task("api", ["src/api"])))

    async def api(launch):
        path = Path(launch.workspace) / "src/api/a.py"
        path.write_text(path.read_text() + f"round{launch.attempt} = True\n")
        return _ok(_block("notes", f"api, round {launch.attempt}"))

    async def web(launch):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        (Path(launch.workspace) / "src/web/new.py").write_text("n = 1\n")
        return _ok(_block("notes", "web"))

    async def review(launch):
        return _ok(_block("review", reviews.pop(0)))

    return Script({"build:lead-1": lead, "build:r1-api": api, "build:r1-web": web,
                   "build:lead-2": _block("summary", "done"), "review": review})


async def test_split_build_review_combines_two_workers_and_the_reviewer_approves(repo):
    """#1136 end to end on the delegate-edit tests' scripted launcher: round 1's two
    workers land, the reviewer asks for changes, round 2 runs on top of round 1, and
    the reviewer, seeing both rounds' changes, approves."""
    from tests.test_flow_delegate_edit import _files

    script = _split_script(repo, [CHANGES, APPROVE])
    result = await _split_runner(repo, script).run()
    assert result.completed, result.stopped
    files = _files(repo)
    assert files["src/api/a.py"] == "src/api/a.py\nround1 = True\nround2 = True\n"
    assert files["src/web/b.py"] == "b = 2\n" and files["src/web/new.py"] == "n = 1\n"
    assert files["a.txt"] == "a\n"
    launches = [(launch.step_id, launch.attempt) for launch in script.launches]
    assert launches[0] == ("build:lead-1", 1)
    assert sorted(launches[1:3]) == [("build:r1-api", 1), ("build:r1-web", 1)]
    # Round 2: the lead plans again with the findings, one worker, the summary, the review.
    assert launches[3:] == [("build:lead-2", 1), ("review", 1), ("build:lead-1", 2),
                            ("build:r1-api", 2), ("build:lead-2", 2), ("review", 2)]
    lead2 = next(launch.prompt for launch in script.launches
                 if launch.step_id == "build:lead-1" and launch.attempt == 2)
    assert "the plan misses the error path" in lead2
    builds = [r for r in result.receipts if r["step"] == "build"]
    assert [(r["attempt"], r["review_round"], r["combine"]["status"]) for r in builds] == [
        (1, 1, "applied"), (2, 2, "applied")]
    # The round-2 reviewer gets Garuda's diff of every file both rounds changed.
    prompt = next(launch.prompt for launch in script.launches
                  if launch.step_id == "review" and launch.attempt == 2)
    for path in ("src/api/a.py", "src/web/b.py", "src/web/new.py"):
        assert path in prompt, path
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review_packet"]["changed_total"] == 3
    approval = meta["review_approvals"]["build"]
    assert approval["status"] == "review_approved" and approval["rounds"] == 2
    assert meta["review"]["independence"]["decision"] == "independent"


async def test_split_build_review_stops_when_its_review_rounds_run_out(repo):
    """Two requests for changes: both rounds are applied, then the flow stops as a
    reviewed role step does (``flow.review_changes_requested``)."""
    from tests.test_flow_delegate_edit import _files

    script = _split_script(repo, [CHANGES, CHANGES])
    result = await _split_runner(repo, script).run()
    assert result.stopped.code == "flow.review_changes_requested"
    assert "after 2 rounds" in str(result.stopped)
    assert [(r["attempt"], r["status"]) for r in result.receipts if r["step"] == "build"] == [
        (1, "done"), (2, "done")]
    assert _files(repo)["src/api/a.py"] == "src/api/a.py\nround1 = True\nround2 = True\n"
    assert [launch.step_id for launch in script.launches].count("build:lead-1") == 2
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_changes_requested"


@pytest.mark.parametrize("shared", ["lead", "coder"])
async def test_split_build_review_refuses_a_reviewer_that_shares_the_lead_or_coder_identity(
        repo, shared):
    """The reviewer runs as the lead's or the coder's harness and model: refused before
    any session, naming the role it collides with."""
    script = _split_script(repo, [APPROVE])
    roles = {**SPLIT_SCRIPTED, "reviewer": dict(SPLIT_SCRIPTED[shared])}
    # The no-edits reviewer on an external harness needs a confinement image or
    # the separated tier before anything else; the separated tier needs neither.
    harness = SPLIT_SCRIPTED[shared]["harness"]
    result = await _split_runner(repo, script, roles,
                                 {harness: {"readonly_without_docker": "copy"}}).run()
    assert result.stopped.code == "flow.review_not_independent", result.stopped
    assert (f'role "reviewer" would run as {harness}, the same identity role "{shared}" '
            "runs, falls back to or consults") in str(result.stopped)
    assert script.launches == []
