"""The packaged ``orchestrate`` flow and the examples of its docs page (#1241).

``garuda flow run orchestrate`` runs here with real harness processes: the fake ACP agent
of ``garuda/acp/fake_agent.py``, with a lead and agents that answer an orchestrate step's
prompts. No model runs.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, orchestrate, packaged
from garuda.interfaces import onboarding
from tests.test_packaged_flows import SPLIT_ROLES, _main, repo  # noqa: F401 - a fixture

REPO_ROOT = Path(__file__).resolve().parents[1]
PAGE = REPO_ROOT / "docs" / "workflows" / "orchestrate.md"
NAME = "orchestrate"
RUNTIMES = "runtimes:\n" + "".join(
    f"  - runtime_id: {rid}\n    kind: acp\n    command: [fake-acp-shim]\n"
    "    version: '1'\n    setup: shim\n" for rid in ("fakea", "fakeb"))
SWITCH = "flows:\n  orchestrate: true\n"

#: The fake ACP agent, playing an orchestrate step: the lead gives two tasks, then a
#: summary; an agent writes the files of its ``paths``. Everything else (the reviewer)
#: answers as the fake's ``artifacts`` profile does.
PLAYER = r'''
import json, os, re, sys
from garuda.acp import fake_agent as fake

artifacts = fake._answer_artifacts


def block(kind, text):
    return f'<garuda-artifact type="{kind}">\n{text}\n</garuda-artifact>'


def answer(session_id, call_id, text, padding):
    lead = re.search(r"this is lead turn (\d+) of at most", text)
    paths = re.search(r"^\| paths: (\[.*\])$", text, flags=re.M)
    if lead and lead.group(1) == "1":
        tasks = [{"id": "greet", "agent": "coder", "task": "Write greet.txt",
                  "paths": ["greet.txt"], "inputs": []},
                 {"id": "docs", "agent": "writer", "task": "Write docs/greet.md",
                  "paths": ["docs"], "inputs": []}]
        reply = block("tasks", json.dumps(tasks))
    elif lead:
        reply = block("summary", "The greeting and its docs are written.")
    elif paths:
        for path in json.loads(paths.group(1)):
            path = os.path.join(fake._DELEGATE["cwd"], path + ("" if "." in path else "/greet.md"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write("hello\n")
        reply = block("notes", "status: done")
    else:
        return artifacts(session_id, call_id, text, padding)
    fake._update(session_id, {"sessionUpdate": "agent_message_chunk", "content": fake._text(reply)})
    fake._result(call_id, {"stopReason": "end_turn"})


fake._answer_artifacts = answer
raise SystemExit(fake.main())
'''


@pytest.fixture
def fake_team(tmp_path, monkeypatch, fake_acp_confinement):
    """The packaged flow's three roles on two fake harnesses; the switch is off."""
    from tests.test_runtime_cli import _on_path

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "player.py").write_text(PLAYER)
    shim = bin_dir / "fake-acp-shim"
    shim.write_text(f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(REPO_ROOT))} exec "
                    f"{shlex.quote(sys.executable)} {shlex.quote(str(tmp_path / 'player.py'))} "
                    '--profile artifacts "$@"\n')
    shim.chmod(0o755)
    _on_path(monkeypatch, bin_dir)
    _settings(RUNTIMES)
    gy.user_path().write_text(SPLIT_ROLES)
    fake_acp_confinement("fakea", "fakeb")


def _settings(text: str) -> None:
    path = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _run(monkeypatch, capsys, workspace, *extra):
    from tests.test_runtime_cli import _hard_deadline

    with _hard_deadline(120):
        return _main(monkeypatch, capsys, "flow", "run", NAME, "-t", "add a greeting",
                     "--workspace", str(workspace), *extra)


def test_the_flow_is_one_orchestrate_step_then_an_independent_reviewer():
    from garuda.scenarios.compile import _limits

    flow = packaged.FLOWS[NAME]
    solve, review = flow["steps"]
    spec = solve["orchestrate"]
    assert spec["lead"] == "lead" and (spec["max_rounds"], spec["max_parallel"]) == (3, 3)
    assert {name: agent["role"] for name, agent in spec["agents"].items()} == {
        "coder": "coder", "tester": "coder", "writer": "coder"}
    assert solve["review"] == {"by": "reviewer", "max_rounds": 1}
    assert review == {"id": "review", "role": "reviewer", "write_policy": "no-edits",
                      "inputs": ["summary"], "outputs": ["review"]}
    assert packaged.required_roles(flow) == ["lead", "coder", "reviewer"]
    # The numbers starters.md gives: 17 sessions a round, two rounds, two reviews (and the
    # estimate counts the reviewer step once more).
    assert _limits(flow)["max_role_invocations"] == 17 * 2 + 1 + 1
    assert packaged.PREVIOUS.get(NAME) is None


@pytest.mark.parametrize("isolation", [[], ["--isolation", "worktree"]])
def test_without_the_switch_it_refuses_and_names_it(repo, fake_team, monkeypatch, capsys,  # noqa: F811
                                                    isolation):
    code, out = _run(monkeypatch, capsys, repo, *isolation)
    assert code == 2, out
    assert orchestrate.DISABLED_STOP in out and orchestrate.SWITCH in out
    assert "Traceback" not in out
    assert SessionStore().list_sessions() == []


def test_without_the_switch_every_other_flow_still_lists_and_runs(repo, fake_team,  # noqa: F811
                                                                  monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "config", "check", "--workspace", str(repo))
    assert code == 0, out
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0, out
    lines = {line.split()[0]: line for line in out.splitlines()}
    assert set(lines) == set(packaged.FLOWS)
    assert lines[NAME].endswith("2 step(s)  roles: lead, coder, reviewer; needs "
                                "flows.orchestrate: true in settings.yaml (off)")
    code, out = _main(monkeypatch, capsys, "config", "show", "--flow", NAME, "--workspace",
                      str(repo))
    assert code == 0 and "roles it needs: lead, coder, reviewer" in out
    code, out = _main(monkeypatch, capsys, "flow", "run", "pair", "-t", "x", "--workspace",
                      str(repo))
    assert code == 0, out


def test_flow_list_says_when_the_switch_is_on(repo, fake_team, monkeypatch, capsys):  # noqa: F811
    _settings(RUNTIMES + SWITCH)
    rows = {row["name"]: row for row in packaged.listing(gy.load_effective(repo))}
    assert rows[NAME]["settings"] == {"flows.orchestrate": True}
    code, out = _main(monkeypatch, capsys, "flow", "list", "--workspace", str(repo))
    assert code == 0 and "needs flows.orchestrate: true in settings.yaml (on)" in out


@pytest.mark.parametrize("isolation", [[], ["--isolation", "worktree"]])
def test_with_the_switch_it_runs_to_a_reviewed_change(repo, fake_team, monkeypatch, capsys,  # noqa: F811
                                                      isolation):
    _settings(RUNTIMES + SWITCH)
    code, out = _run(monkeypatch, capsys, repo, *isolation)
    assert code == 0, out
    assert "[garuda] solve (attempt 1): done" in out
    assert "The greeting and its docs are written." in out
    assert "review_approved after 1 round(s) (a review, not verification)" in out
    (flow,) = [meta for meta in SessionStore().list_sessions() if meta.get("flow")]
    solve = next(r for r in engine.receipts(SessionStore(), flow["session_id"])
                 if r["step"] == "solve")
    assert [(t["id"], t["agent"], t["status"], t["changed"])
            for t in solve["rounds"][0]["tasks"]] == [
        ("r1-greet", "coder", "done", ["greet.txt"]),
        ("r1-docs", "writer", "done", ["docs/greet.md"])]
    assert solve["combine"]["status"] == "applied"
    if not isolation:
        assert (repo / "greet.txt").read_text() == "hello\n"
        assert (repo / "docs" / "greet.md").read_text() == "hello\n"
    else:
        assert not (repo / "greet.txt").exists()  # the change is in the flow's own worktree


def test_the_plain_fake_agent_cannot_lead_the_step(repo, fake_team, tmp_path,  # noqa: F811
                                                   monkeypatch, capsys):
    """The typed reason ``tests/flow_matrix.py`` gives for leaving this flow out."""
    from tests.test_runtime_cli import _install_shim

    _settings(RUNTIMES + SWITCH)
    _install_shim(tmp_path / "bin", profile="artifacts")
    code, out = _run(monkeypatch, capsys, repo)
    assert code == 3 and "flow.tasks_invalid" in out, out


def _init(monkeypatch, capsys, workspace, tmp_path):
    bin_dir = tmp_path / "only-claude"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "claude-agent-acp").write_text("#!/bin/sh\nexit 0\n")
    (bin_dir / "claude-agent-acp").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    code, out = _main(monkeypatch, capsys, "init", "--workspace", str(workspace), "--flows",
                      NAME, "--model", "claude=sonnet", "--model", "claude=opus", "--yes")
    assert code == 0, out
    return gy.load_file(gy.user_path()), out


def test_init_with_the_switch_off_names_it_and_writes_a_file_that_loads(
        repo, tmp_path, monkeypatch, capsys):  # noqa: F811
    doc, out = _init(monkeypatch, capsys, repo, tmp_path)
    assert "NOT SET flows.orchestrate: true (for orchestrate)" in out
    assert "`flows: {orchestrate: true}`" in out
    assert NAME not in doc.get("flows", {}) and "approvals" not in doc
    assert {"lead", "coder", "reviewer"} <= set(doc["roles"])
    gy.load_effective(repo)  # a copy of the flow would be refused (config.orchestrate_disabled)
    assert not Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).exists()  # init never writes it


def test_init_with_the_switch_on_copies_the_flow_with_a_guardrail_reviewer(
        repo, tmp_path, monkeypatch, capsys):  # noqa: F811
    _settings(SWITCH)
    doc, out = _init(monkeypatch, capsys, repo, tmp_path)
    assert "NOT SET" not in out
    assert "write_policy" not in doc["flows"][NAME]["steps"][-1]
    assert "independent review: reviewer runs as claude · opus" in out
    gy.load_effective(repo)


def test_init_without_flows_still_proposes_no_orchestrate_flow():
    assert NAME not in onboarding._guardrail_flows()
    assert NAME not in onboarding.FLOW_INVOCATIONS


# --- the examples of docs/workflows/orchestrate.md --------------------------------------------


def _plan(resolved, role: str):
    from dataclasses import replace

    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime.roles import plan_role

    return plan_role(replace(resolved, role=role), prepare_runtime_catalog(str(REPO_ROOT)))


def _example(title: str, flow: str) -> dict:
    blocks = re.findall(r"^( *)```yaml title=\"([^\"]+)\"\n(.*?)^ *```$", PAGE.read_text(),
                        flags=re.MULTILINE | re.DOTALL)
    (found,) = [text for indent, name, body in blocks if name == title
                for text in [re.sub(rf"^{indent}", "", body, flags=re.MULTILINE)]
                if f"\n  {flow}:\n" in text]
    return gy.load_text(found)


@pytest.mark.parametrize("flow", ["solve", "mixed-team"])
def test_each_example_loads_with_the_switch_and_every_model_can_be_set(flow):
    from garuda.runtime import roles

    doc = _example("~/.agent/garuda.yaml", flow)
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(doc), None)
    assert refused.value.code == orchestrate.CONFIG_DISABLED
    _settings(SWITCH)
    resolved = gy.resolve(gy.parse(doc), None)
    assert orchestrate.is_orchestrate(resolved.config["flows"][flow]["steps"][0])
    for name in resolved.config["roles"]:
        roles.check_provable(_plan(resolved, name))


def test_the_mixed_example_starts_its_lead_and_mixes_three_harnesses(
        repo, tmp_path, monkeypatch, capsys):  # noqa: F811
    """Every preflight of a real start passes (roles, review independence, the read-only
    reviewer); the first launch, the lead's, is then refused: no harness starts."""
    from tests.test_init_flows import _bin, _first_launch

    _settings(SWITCH)
    doc = _example("~/.agent/garuda.yaml", "mixed-team")
    gy.user_path().write_text(gy.dump(doc))
    _bin(tmp_path, monkeypatch, "claude-agent-acp", "codex-acp", "pi-acp")
    launches, out = _first_launch(monkeypatch, capsys, repo, "mixed-team")
    assert launches == ["solve:lead-1"], out
    step = gy.load_effective(repo).config["flows"]["mixed-team"]["steps"][0]
    ran = {name: (doc["roles"][agent["role"]]["harness"], doc["roles"][agent["role"]].get("model_id"))
           for name, agent in step["orchestrate"]["agents"].items()}
    boss = doc["roles"][step["orchestrate"]["lead"]]
    assert (boss["harness"], boss["model_id"]) == ("claude", "opus")
    assert ran["coder"] == ("pi", None) and ran["tester"][0] == "codex"
    assert ran["docs"] == ("claude", "sonnet")


def test_pi_takes_no_model_id_and_only_yolo():
    """What the page says of the example's ``pi`` role."""
    from garuda.runtime import roles

    def plan(**role):
        doc = {"version": 1, "roles": {"coder": {"harness": "pi", **role}}}
        return _plan(gy.resolve(gy.parse(doc), None), "coder")

    roles.check_provable(plan(permissions="yolo"))
    with pytest.raises(roles.RoleRefused) as refused:
        roles.check_provable(plan(permissions="yolo", model_id="x"))
    assert refused.value.code == "role.options_unproven"
    for permission in ("smart", "auto"):
        with pytest.raises(roles.RoleRefused) as refused:
            roles.check_mode("pi", permission, "code", adapter_version="1", permission=permission,
                             set_by_garuda=False)
        assert refused.value.code == "role.mode_unenforced"
    roles.check_mode("pi", "yolo", "code", adapter_version="1", permission="yolo",
                     set_by_garuda=False)


def test_the_reply_examples_are_tasks_garuda_accepts():
    from garuda.flows.delegate import validate_tasks

    blocks = re.findall(r'<garuda-artifact type="tasks">\n(.*?)\n</garuda-artifact>',
                        PAGE.read_text(), flags=re.DOTALL)
    assert len(blocks) == 2
    for text in blocks:
        tasks, why = validate_tasks(text, 3, orchestrate.task_schema(["scout", "coder", "tester"]))
        assert why is None and tasks == json.loads(text)
