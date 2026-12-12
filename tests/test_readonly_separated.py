"""The opt-in separated read-only tier without Docker (#1137).

``harnesses.<name>.readonly_without_docker: copy`` (user file only) lets a read-only
flow step or parallel member on Claude Code or Codex run on the host against a
throwaway copy of the workspace snapshot, in the harness's read-only mode with every
ask denied, when no confinement image is configured. It is labelled ``separated``,
never ``confinement`` or Docker. With the setting unset nothing changes.
"""

import asyncio
import json
import os
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.config.garuda_yaml import GarudaConfigError
from garuda.core.sessions import SessionStore
from garuda.flows.engine import FlowRunner, FlowStopped, StepLaunch, StepResult
from garuda.workspace import confined_acp as ca
from garuda.workspace.no_edits import manifest
from tests.test_delegate_approvals import claude_fake  # noqa: F401  (fixture)
from tests.test_parallel_review import repo  # noqa: F401  (fixture)

COPY = {"readonly_without_docker": "copy"}
IMAGE = {"confinement": {"image": "my-claude-acp:latest"}}
PLAN = '<garuda-artifact type="plan">\nread it all\n</garuda-artifact>'
PATCH = '<garuda-artifact type="patch">\nchanged a\n</garuda-artifact>'
REVIEW = '<garuda-artifact type="review">\nverdict: approve\n</garuda-artifact>'
ROLES = {"scout": {"harness": "claude", "permissions": "readonly"},
         "critic": {"harness": "codex", "permissions": "readonly"},
         "coder": {"harness": "native", "model_id": "a/1"},
         "reviewer": {"harness": "claude", "permissions": "readonly"}}
SEQUENTIAL = [{"id": "plan", "role": "scout", "write_policy": "no-edits", "outputs": ["plan"]}]
REVIEWED = [{"id": "build", "role": "coder", "outputs": ["patch"],
             "review": {"by": "reviewer", "max_rounds": 0}},
            {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]}]
GROUP = [{"id": "reviews", "parallel": ["critic", "scout"], "outputs": ["review"]}]


def _config(steps, *, claude=None, codex=None, roles=None):
    return {"version": 1, "harnesses": {"claude": claude or {}, "codex": codex or {}},
            "roles": {**ROLES, **(roles or {})}, "flows": {"f": {"steps": steps}}}


def _runner(repo, launcher, config):  # noqa: F811
    resolved = gy.resolve(gy.parse(config), None)
    return FlowRunner(SessionStore(), repo, "f", resolved.config["flows"]["f"], resolved,
                      task="look at it", launcher=launcher)


class Launcher:
    """A fake launcher: records each launch; ``write`` runs in the agent's place."""

    def __init__(self, write=None):
        self.launches: list[StepLaunch] = []
        self.write = write

    async def __call__(self, launch):
        self.launches.append(launch)
        if self.write is not None:
            self.write(launch)
        step = launch.step_id.split(":")[0]
        output = {"plan": PLAN, "build": PATCH}.get(step, REVIEW)
        if step == "build":
            (Path(launch.workspace) / "a.txt").write_text("changed\n")
        return StepResult(str(uuid.uuid4()), True, output)


def _no_docker_label(record):
    """Nothing reports Docker or a ``confinement`` record (guard labels say "not
    confinement", which is the point)."""
    text = json.dumps(record).lower()
    assert "docker" not in text and '"confinement"' not in text and "confined\"" not in text, text


# --- the setting off: every refusal as today --------------------------------------------


async def test_without_the_setting_a_read_only_external_step_refuses_as_today(repo):  # noqa: F811
    launcher = Launcher()
    result = await _runner(repo, launcher, _config(SEQUENTIAL)).run()
    assert result.stopped.code == "workspace.readonly_unenforced"
    assert "no confinement image" in str(result.stopped)
    assert launcher.launches == []


@pytest.mark.parametrize("role, code", [
    ({"harness": "claude"}, "flow.parallel_reviewer_not_readonly"),
    ({"harness": "claude", "permissions": "readonly"}, "workspace.readonly_unenforced"),
])
async def test_without_the_setting_a_parallel_external_member_refuses_as_today(
        repo, role, code):  # noqa: F811
    launcher = Launcher()
    native = {"harness": "native", "model_id": "b/1"}
    result = await _runner(repo, launcher, _config(GROUP, roles={"scout": role,
                                                                 "critic": native})).run()
    assert result.stopped.code == code
    assert launcher.launches == []


async def test_a_member_without_permissions_readonly_still_refuses_with_the_setting(
        repo):  # noqa: F811
    launcher = Launcher()
    config = _config(GROUP, claude=COPY, codex=COPY, roles={"scout": {"harness": "claude"}})
    result = await _runner(repo, launcher, config).run()
    assert result.stopped.code == "flow.parallel_reviewer_not_readonly"
    assert launcher.launches == []


async def test_an_ordinary_launch_passes_no_separated_keyword(monkeypatch, tmp_path):
    from garuda.flows.launch import launch_step
    from garuda.interfaces import runtime_cli
    from garuda.runtime.roles import RolePlan

    seen = []

    async def fake_run(task, **kwargs):
        seen.append(kwargs)
        return {"session_id": kwargs["session_id"], "status": "completed", "reply": "ok"}

    monkeypatch.setattr(runtime_cli, "run_acp_task", fake_run)
    plan = RolePlan(role="scout", runtime_id="claude", kind="acp", permissions="readonly")
    for separated in (False, True):
        await launch_step(StepLaunch(flow_session="f", step_id="s", role="scout", role_plan=plan,
                                     prompt="p", workspace=str(tmp_path), capability=None,
                                     attempt=1, no_edits=True, store=SessionStore(),
                                     separated=separated))
    assert "separated" not in seen[0] and seen[1]["separated"] is True


# --- the tier decision ------------------------------------------------------------------


@pytest.mark.parametrize("harness, runtime, tier", [
    ({}, "claude", None),
    (COPY, "claude", "separated"),
    (COPY, "codex", "separated"),
    (COPY, "opencode", None),  # no mode Garuda can classify as read-only
    ({**COPY, **IMAGE}, "claude", "docker"),  # with an image the setting has no effect
    (IMAGE, "claude", "docker"),
])
def test_the_tier_each_harness_would_use(harness, runtime, tier):
    assert ca.readonly_tier(harness, runtime) == tier


def test_doctor_reports_the_tier_only_for_a_harness_that_sets_it():
    from garuda.interfaces.onboarding import readonly_tier_diagnostics

    found = readonly_tier_diagnostics({"claude": COPY, "codex": {**COPY, **IMAGE},
                                       "opencode": COPY, "aider": {}})
    assert [(d.code, d.level) for d in found] == [
        ("readonly.separated", "info"), ("readonly.docker", "info"),
        ("readonly.separated_unsupported", "warning")]
    assert "not confined" in found[0].message
    assert readonly_tier_diagnostics({"claude": IMAGE, "codex": {}}) == []


# --- configuration ----------------------------------------------------------------------


def test_the_setting_is_user_only_and_accepts_only_copy():
    user = gy.parse({"version": 1, "harnesses": {"claude": COPY}})
    assert user["harnesses"]["claude"] == COPY
    with pytest.raises(GarudaConfigError) as caught:
        gy.parse({"version": 1, "harnesses": {"claude": {"readonly_without_docker": "host"}}})
    assert caught.value.path == "harnesses.claude.readonly_without_docker"
    with pytest.raises(GarudaConfigError) as caught:
        gy.resolve(gy.parse({"version": 1, "harnesses": {"claude": {}}}),
                   gy.parse({"version": 1, "harnesses": {"claude": COPY}}))
    assert (caught.value.code, caught.value.path) == (
        "config.project_widening", "harnesses.claude.readonly_without_docker")


# --- the setting on, no image -----------------------------------------------------------


async def test_a_no_edits_step_runs_separated_on_a_throwaway_copy(repo):  # noqa: F811
    before = manifest(repo)
    launcher = Launcher()
    result = await _runner(repo, launcher, _config(SEQUENTIAL, claude=COPY)).run()
    assert result.completed, result.stopped
    (launch,) = launcher.launches
    assert launch.separated is True and launch.capability is None
    copy = Path(launch.workspace)
    assert copy != repo and repo not in copy.parents and not copy.exists()  # deleted after
    (receipt,) = result.receipts
    assert receipt["readonly_tier"] == "separated" and receipt["copy_removed"] is True
    assert receipt["copy_check"]["result"] == "unchanged"
    assert receipt["no_edits"]["result"] == "unchanged" and len(receipt["outputs"]) == 1
    _no_docker_label(receipt)
    assert manifest(repo) == before


async def test_a_terminal_reviewer_runs_separated_and_its_review_says_so(repo):  # noqa: F811
    from garuda.core.read_model import _attempt
    from garuda.interfaces.main import _review_approval_lines

    launcher = Launcher()
    runner = _runner(repo, launcher, _config(REVIEWED, claude=COPY))
    result = await runner.run()
    assert result.completed, result.stopped
    build, review = launcher.launches
    assert build.separated is False and build.workspace == str(repo)  # the coder: as today
    assert review.separated is True and review.workspace != str(repo)
    receipt = next(r for r in result.receipts if r["step"] == "review")
    assert receipt["readonly_tier"] == "separated"
    meta = SessionStore().load_meta(result.flow_session)
    approval = meta["review_approvals"]["build"]
    assert approval["readonly_tier"] == "separated"
    assert approval["reviewer"]["readonly_tier"] == "separated"
    assert meta["review"]["readonly_tier"] == "separated"
    _no_docker_label(meta["review"])
    (line,) = _review_approval_lines(meta)
    assert "separated" in line and "not confined" in line
    assert _attempt(receipt)["readonly_tier"] == "separated"
    assert "readonly_tier" not in _attempt(result.receipts[0])  # the coder's attempt


async def test_a_parallel_group_runs_separated_members_on_its_snapshot(repo):  # noqa: F811
    before = manifest(repo)
    launcher = Launcher()
    result = await _runner(repo, launcher, _config(GROUP, claude=COPY, codex=COPY)).run()
    assert result.completed, result.stopped
    assert {launch.separated for launch in launcher.launches} == {True}
    (workspace,) = {launch.workspace for launch in launcher.launches}
    assert workspace != str(repo) and not Path(workspace).exists()
    (receipt,) = result.receipts
    assert receipt["readonly_tier"] == "separated" and receipt["copy_removed"] is True
    assert [m["readonly_tier"] for m in receipt["members"]] == ["separated", "separated"]
    assert len(receipt["outputs"]) == 2
    _no_docker_label(receipt["members"])
    assert manifest(repo) == before


async def test_the_dashboard_labels_a_separated_attempt_and_its_members(repo):  # noqa: F811
    """The shipped session renderer, fed the read model of real separated receipts,
    says `separated` (and "not confined") and never Docker; an ordinary attempt
    gets no such label."""
    from garuda.core.read_model import _attempt
    from tests.test_web_live_step import _node

    group = await _runner(repo, Launcher(), _config(GROUP, claude=COPY, codex=COPY)).run()
    reviewed = await _runner(repo, Launcher(), _config(REVIEWED, claude=COPY)).run()
    assert group.completed and reviewed.completed
    attempts = {"group": _attempt(group.receipts[0]),
                "coder": _attempt(reviewed.receipts[0]),
                "reviewer": _attempt(reviewed.receipts[-1])}
    script = "const attempts = " + json.dumps(attempts) + r""";
const html = (id, a) => context.flowHtml({name: "f", state: "completed", stop: null, in_flight: null,
  steps: [{id: id, attempts: [a]}]}, null, {});
console.log(JSON.stringify({group: html("reviews", attempts.group),
  coder: html("build", attempts.coder), reviewer: html("review", attempts.reviewer)}));
"""
    out = _node(script)
    for key in ("group", "reviewer"):
        assert "separated (copy, not confined)" in out[key], out[key]
        assert "docker" not in out[key].lower()
    assert out["group"].count("(separated)") == 2  # each parallel member
    assert "separated" not in out["coder"]


async def test_opencode_refuses_the_tier_and_says_why(repo):  # noqa: F811
    launcher = Launcher()
    config = _config(SEQUENTIAL, roles={"scout": {"harness": "opencode", "permissions": "readonly"}})
    config["harnesses"]["opencode"] = COPY
    result = await _runner(repo, launcher, config).run()
    assert result.stopped.code == "workspace.readonly_unenforced"
    assert "not supported on opencode" in str(result.stopped)
    assert launcher.launches == []


# --- writes ------------------------------------------------------------------------------


async def test_a_step_that_edits_its_copy_leaves_the_workspace_and_is_withheld(
        repo):  # noqa: F811
    before = manifest(repo)
    launcher = Launcher(write=lambda launch: (Path(launch.workspace) / "a.txt").write_text("x"))
    result = await _runner(repo, launcher, _config(SEQUENTIAL, claude=COPY)).run()
    assert manifest(repo) == before
    assert result.stopped.code == "flow.no_edits_changed"
    assert "throwaway copy" in str(result.stopped)
    (receipt,) = result.receipts
    assert receipt["copy_check"]["result"] == "changed" and receipt["outputs"] == []
    assert receipt["no_edits"]["result"] == "unchanged" and receipt["copy_removed"] is True


async def test_a_member_that_edits_its_snapshot_stops_the_group(repo):  # noqa: F811
    before = manifest(repo)

    def write(launch):
        if launch.step_id.endswith(":scout"):
            (Path(launch.workspace) / "planted.txt").write_text("x")

    launcher = Launcher(write=write)
    result = await _runner(repo, launcher, _config(GROUP, claude=COPY, codex=COPY)).run()
    assert result.stopped.code == "flow.parallel_changed"
    assert result.receipts[0]["outputs"] == [] and manifest(repo) == before


@pytest.mark.parametrize("steps", [SEQUENTIAL, GROUP])
async def test_an_absolute_path_write_into_the_workspace_withholds_the_output(
        repo, steps):  # noqa: F811
    launcher = Launcher(write=lambda launch: (repo / "sneaky.txt").write_text("x"))
    result = await _runner(repo, launcher, _config(steps, claude=COPY, codex=COPY)).run()
    expected = "flow.no_edits_changed" if steps is SEQUENTIAL else "flow.parallel_changed"
    assert result.stopped.code == expected
    assert result.receipts[0]["outputs"] == []


async def test_a_read_only_role_without_no_edits_is_still_compared(repo):  # noqa: F811
    steps = [{"id": "plan", "role": "scout", "outputs": ["plan"]}]  # permissions: readonly only
    launcher = Launcher(write=lambda launch: (repo / "sneaky.txt").write_text("x"))
    result = await _runner(repo, launcher, _config(steps, claude=COPY)).run()
    assert result.stopped.code == "flow.no_edits_changed"
    assert result.receipts[0]["outputs"] == []


def _make_repo(root):
    import subprocess

    path = root / "repo"
    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    for argv in (["init", "-q"], ["add", "."], ["commit", "-qm", "base"]):
        if argv[0] == "add":
            (path / "a.txt").write_text("a\n")
        subprocess.run(["git", "-C", str(path), *argv], check=True, capture_output=True, env=env)
    return path


def _workspace_guard_dropped(mp):
    """The planted bug: a separated step's real workspace is no longer compared."""
    from garuda.workspace import no_edits

    real = no_edits.NoEditsGuard

    class Blind(real):
        def check(self):
            result = super().check()
            if "snapshots" not in str(self.workspace):
                return no_edits.GuardResult()
            return result

    mp.setattr(no_edits, "NoEditsGuard", Blind)


async def _absolute_write_scenario(root):
    path = _make_repo(root)
    launcher = Launcher(write=lambda launch: (path / "sneaky.txt").write_text("x"))
    result = await _runner(path, launcher, _config(SEQUENTIAL, claude=COPY)).run()
    code = result.stopped.code if result.stopped else None
    assert code == "flow.no_edits_changed", f"stopped with {code}"
    assert result.receipts[0]["outputs"] == []


def test_a_separated_step_always_compares_the_real_workspace(tmp_path):
    from tests.planted_bugs import Fault, assert_catches

    assert_catches(_absolute_write_scenario,
                   Fault("separated step not compared", _workspace_guard_dropped,
                         r"stopped with None"),
                   tmp_path)


# --- an image, a checked flow -----------------------------------------------------------


async def test_with_an_image_the_setting_has_no_effect(repo, monkeypatch):  # noqa: F811
    launcher = Launcher()
    result = await _runner(repo, launcher, _config(SEQUENTIAL, claude={**COPY, **IMAGE})).run()
    assert result.completed, result.stopped
    (launch,) = launcher.launches
    assert launch.separated is False and launch.workspace == str(repo)  # the Docker path
    assert "readonly_tier" not in result.receipts[0]
    # A group proves its image first, as today: no Docker, no launch.
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    launcher = Launcher()
    config = _config(GROUP, claude={**COPY, **IMAGE}, codex={**COPY, **IMAGE})
    result = await _runner(repo, launcher, config).run()
    assert result.stopped.code == "workspace.readonly_unenforced"
    assert "Docker is not available" in str(result.stopped)
    assert launcher.launches == []


def test_a_checked_or_owned_flow_keeps_requiring_docker(repo):  # noqa: F811
    """A runner built as a checked flow (a frozen verification request, as
    `garuda flow run --check` builds it) refuses the tier; the same flow unchecked
    takes it."""
    from types import SimpleNamespace

    from garuda.core.permissions import PermissionEngine

    config = _config(SEQUENTIAL, claude=COPY)
    unchecked = _runner(repo, Launcher(), config)
    plan = unchecked._role_plan("scout", step="plan")
    assert unchecked._separated(plan, no_edits=True) is True
    resolved = gy.resolve(gy.parse(config), None)
    checked = FlowRunner(SessionStore(), repo, "f", resolved.config["flows"]["f"], resolved,
                         task="look at it", launcher=Launcher(),
                         verification_request=SimpleNamespace(checks=("pytest",)),
                         verification_permissions=PermissionEngine(mode="smart",
                                                                   workspace_root=repo))
    assert checked.require_owned is True
    assert checked._separated(plan, no_edits=True) is False
    with pytest.raises(FlowStopped) as caught:
        checked._check_confinement_image(SEQUENTIAL[0], plan, no_edits=True)
    assert caught.value.code == "workspace.readonly_unenforced"
    assert "requires Docker confinement" in str(caught.value)


async def test_the_owned_launcher_still_refuses_without_an_image(repo):  # noqa: F811
    from garuda.runtime.owned_role import prepare_owned_step
    from garuda.runtime.roles import RolePlan, RoleRefused

    plan = RolePlan(role="scout", runtime_id="claude", kind="acp", permissions="readonly",
                    harness=dict(COPY))
    with pytest.raises(RoleRefused) as caught:
        await asyncio.to_thread(prepare_owned_step, StepLaunch(
            flow_session="f", step_id="plan", role="scout", role_plan=plan, prompt="p",
            workspace=str(repo), capability=None, attempt=1, no_edits=True,
            store=SessionStore(), require_owned=True))
    assert caught.value.code == "workspace.readonly_unenforced"


# --- end to end against the fake agent as Claude ----------------------------------------


def _plan(harness):
    from garuda.runtime.roles import RolePlan

    return RolePlan(role="scout", runtime_id="claude", kind="acp", permissions="readonly",
                    harness=harness)


async def _launch(copy, harness, *, separated=True):
    from garuda.flows.launch import launch_step

    return await asyncio.wait_for(launch_step(StepLaunch(
        flow_session="f", step_id="plan", role="scout", role_plan=_plan(harness), prompt="look",
        workspace=str(copy), capability=None, attempt=1, no_edits=True, store=SessionStore(),
        separated=separated)), 90)


async def test_a_separated_session_runs_in_ask_first_mode_with_asks_denied(
        tmp_path, claude_fake):  # noqa: F811
    claude_fake.write_text("--approval-kind edit")
    copy = tmp_path / "copy"
    copy.mkdir()
    outcome = await _launch(copy, dict(COPY))
    meta = SessionStore().load_meta(outcome.session_id)
    assert meta["readonly_tier"]["kind"] == "separated"
    assert meta["readonly_tier"]["method"] == "copy"
    assert meta["readonly_tier"]["mode"] == "default" and "workspace" not in meta["readonly_tier"]
    # The mode recorded is the one the agent confirmed, not a table's (review nit).
    assert meta["readonly_tier"]["mode"] == meta["acp_mode"]["mode"]
    assert "confinement" not in meta
    assert meta["acp_mode"]["mode"] == "default" and meta["acp_mode"]["authority"] == "readonly"
    assert "enforced_by" not in meta["acp_mode"]
    records = [v for k, v in meta.items() if k.startswith("approval:")]
    assert records and {r["outcome"] for r in records} == {"deny"}


@pytest.mark.parametrize("harness", [{}, {**COPY, **IMAGE}])
async def test_the_launch_refuses_separated_unless_opted_in_without_an_image(
        tmp_path, claude_fake, harness):  # noqa: F811
    claude_fake.write_text("")
    copy = tmp_path / "copy"
    copy.mkdir()
    with pytest.raises(ca.ConfinementRefused):
        await _launch(copy, harness)


def _sent(record):
    return [json.loads(line) for line in record.read_text().splitlines()]


async def test_a_separated_claude_session_asks_the_adapter_to_remove_write_and_shell_tools(
        tmp_path, claude_fake):  # noqa: F811
    """claude-agent-acp passes `_meta.claudeCode.options` to the Claude Agent SDK; a
    separated session sends `disallowedTools` for its file-write and shell tools."""
    record = tmp_path / "sent.jsonl"
    claude_fake.write_text(f"--record-meta {record}")
    copy = tmp_path / "copy"
    copy.mkdir()
    outcome = await _launch(copy, dict(COPY))
    (sent,) = _sent(record)
    assert sent["method"] == "session/new"
    assert sent["keys"] == ["_meta", "cwd", "mcpServers"]
    tools = sent["_meta"]["claudeCode"]["options"]["disallowedTools"]
    assert {"Bash", "Write", "Edit", "MultiEdit", "NotebookEdit"} <= set(tools)
    assert set(sent["_meta"]) == {"claudeCode"} and set(sent["_meta"]["claudeCode"]) == {"options"}
    assert list(sent["_meta"]["claudeCode"]["options"]) == ["disallowedTools"]
    meta = SessionStore().load_meta(outcome.session_id)
    assert meta["readonly_tier"]["disallowed_tools"] == tools


@pytest.mark.parametrize("harness", [{}, dict(COPY)])
async def test_any_other_claude_session_sends_no_meta(tmp_path, claude_fake, harness):  # noqa: F811
    """Flag off (or on, for a session that is not separated): `session/new` is
    exactly `cwd` and `mcpServers`, as before #1137."""
    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    record = tmp_path / "sent.jsonl"
    claude_fake.write_text(f"--record-meta {record}")
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    plan = RolePlan(role="researcher", runtime_id="claude", kind="acp", permissions="smart",
                    harness=harness)
    outcome = await asyncio.wait_for(launch_step(StepLaunch(
        flow_session="f", step_id="research", role="researcher", role_plan=plan,
        prompt="look", workspace=str(scratch), capability=None, attempt=1, no_edits=False,
        store=SessionStore(), harness_mode="default")), 90)
    (sent,) = _sent(record)
    assert sent == {"method": "session/new", "keys": ["cwd", "mcpServers"], "_meta": None}
    assert "readonly_tier" not in SessionStore().load_meta(outcome.session_id)


def test_only_the_claude_adapter_is_sent_a_tool_removal():
    meta = ca.separated_session_meta("claude")
    assert meta == {"claudeCode": {"options": {
        "disallowedTools": list(ca.SEPARATED_DISALLOWED_TOOLS["claude"])}}}
    assert ca.separated_session_meta("codex") is None  # read-only is Codex's own sandbox
    assert ca.separated_session_meta("opencode") is None


async def test_the_client_sends_meta_only_when_given():
    from garuda.acp.client import AcpProcess

    sent = []

    class Probe(AcpProcess):
        async def _handshake_call(self, method, params, *, timeout=None):
            sent.append((method, params))
            return {"sessionId": "s1"}

    probe = Probe(["true"])
    await probe.session_new("/x", [])
    await probe.session_new("/x", [], meta={"claudeCode": {}})
    await probe.session_load("s1", "/x", [])
    await probe.session_load("s1", "/x", [], meta={"claudeCode": {}})
    assert [sorted(params) for _method, params in sent] == [
        ["cwd", "mcpServers"], ["_meta", "cwd", "mcpServers"],
        ["cwd", "mcpServers", "sessionId"], ["_meta", "cwd", "mcpServers", "sessionId"]]


# --- the flow CLI's labels -----------------------------------------------------------------


def test_flow_run_and_flow_show_label_a_separated_reviewer(repo, monkeypatch, capsys):  # noqa: F811
    """`garuda flow run`'s summary and `garuda flow show` say a separated step ran
    separated and not confined; the coder's lines carry no such label."""
    from tests.test_runtime_cli import _main

    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(json.dumps(_config(REVIEWED, claude=COPY)))
    monkeypatch.setattr("garuda.flows.launch.launch_step", Launcher())
    code, out = _main(monkeypatch, capsys, "flow", "run", "f", "-t", "look at it",
                      "--workspace", str(repo))
    assert code == 0, out
    lines = out.splitlines()
    assert "[garuda] review (attempt 1): done (read-only: separated, not confined)" in lines
    assert "[garuda] build (attempt 1): done" in lines
    assert ("[garuda] review_approved after 1 round(s) (a review, not verification; "
            "the reviewer ran separated on a throwaway copy, not confined)") in lines
    assert "docker" not in out.lower()
    flow_id = json.loads(next(line for line in lines if line.startswith("{")))["flow_session"]

    code, out = _main(monkeypatch, capsys, "flow", "show", flow_id, "--workspace", str(repo))
    assert code == 0, out
    (review,) = [line for line in out.splitlines() if line.startswith("  review (attempt 1)")]
    (build,) = [line for line in out.splitlines() if line.startswith("  build (attempt 1)")]
    assert review.endswith("; read-only: separated (a throwaway copy, not confined)"), review
    assert "separated" not in build
    assert "reviewer ran separated on a throwaway copy, not confined" in out  # approval line
    assert "docker" not in out.lower()


def test_the_runtime_refuses_separated_for_anything_but_a_readonly_role(tmp_path):
    from garuda.interfaces.runtime_cli import run_acp_task
    from garuda.runtime.roles import RolePlan

    smart = RolePlan(role="c", runtime_id="claude", kind="acp", permissions="smart",
                     harness=dict(COPY))
    with pytest.raises(ValueError):
        asyncio.run(run_acp_task("t", runtime_id="claude", workspace=str(tmp_path),
                                 role_plan=smart, separated=True))
    assert os.listdir(tmp_path) == []


# --- a branching flow (#1054): every visit of a separated step gets its own copy ----------

BRANCHED = [{"id": "build", "role": "coder", "outputs": ["patch"]},
            {"id": "plan", "role": "scout", "write_policy": "no-edits", "inputs": ["patch"],
             "outputs": ["plan"], "on_result": {"flow.step_failed": "fix"}, "max_hops": 2},
            {"id": "fix", "role": "coder", "outputs": ["patch"], "on_result": {"done": "plan"}}]


class BranchLauncher(Launcher):
    """The separated ``plan`` step fails or passes per visit, as listed; ``edit``
    makes it write into whatever workspace it was given."""

    def __init__(self, *passes, edit=False):
        super().__init__()
        self.passes, self.edit = list(passes), edit

    async def __call__(self, launch):
        if launch.step_id == "fix":
            self.launches.append(launch)
            return StepResult(str(uuid.uuid4()), True, PATCH)
        if launch.step_id != "plan":
            return await super().__call__(launch)
        self.launches.append(launch)
        if self.edit:
            (Path(launch.workspace) / "a.txt").write_text("x")
        if self.passes.pop(0):
            return StepResult(str(uuid.uuid4()), True, PLAN)
        return StepResult(str(uuid.uuid4()), False, "")


async def test_a_routed_separated_step_gets_a_fresh_copy_on_every_visit(repo):  # noqa: F811
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: true\n")
    launcher = BranchLauncher(False, True)
    result = await _runner(repo, launcher, _config(BRANCHED, claude=COPY)).run()
    assert result.completed, result.stopped
    assert [(launch.step_id, launch.attempt, launch.separated)
            for launch in launcher.launches] == [
        ("build", 1, False), ("plan", 1, True), ("fix", 1, False), ("plan", 2, True)]
    coder = [launch for launch in launcher.launches if not launch.separated]
    assert {launch.workspace for launch in coder} == {str(repo)}  # the coder: as today
    copies = [Path(launch.workspace) for launch in launcher.launches if launch.separated]
    assert len(set(copies)) == 2 and repo not in copies and not any(c.exists() for c in copies)
    plans = [r for r in result.receipts if r["step"] == "plan"]
    assert [(r["attempt"], r["status"]) for r in plans] == [(1, "stopped"), (2, "done")]
    for receipt in plans:  # the failed visit that routed is separated and cleaned up too
        assert receipt["readonly_tier"] == "separated" and receipt["copy_removed"] is True
        assert receipt["copy_check"]["result"] == "unchanged"
        _no_docker_label(receipt)
    path = SessionStore().load_meta(result.flow_session)["flow_branch"]["path"]
    assert [(row["step"], row["attempt"], row["result"]) for row in path] == [
        ("build", 1, "done"), ("plan", 1, "flow.step_failed"), ("fix", 1, "done"),
        ("plan", 2, "done")]


async def test_a_separated_step_that_edits_its_copy_is_never_routed(repo):  # noqa: F811
    """Changing its copy fails closed with flow.no_edits_changed, which no route
    takes, even though the step routes flow.step_failed to fix."""
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  branching: true\n")
    launcher = BranchLauncher(True, edit=True)
    result = await _runner(repo, launcher, _config(BRANCHED, claude=COPY)).run()
    assert result.stopped.code == "flow.no_edits_changed"
    assert [launch.step_id for launch in launcher.launches] == ["build", "plan"]  # no fix
    (receipt,) = [r for r in result.receipts if r["step"] == "plan"]
    assert receipt["copy_check"]["result"] == "changed" and receipt["outputs"] == []
    assert receipt["copy_removed"] is True
