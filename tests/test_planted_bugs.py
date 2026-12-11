"""Guarantee scenarios with their planted-bug runs, and the helper itself (#1052)."""

import os
import subprocess
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import artifacts as art
from garuda.flows.engine import FlowRunner, StepResult
from garuda.workspace import no_edits
from tests.planted_bugs import Fault, assert_catches
from tests.test_flows import _block

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, env=ENV)


def _repo(root: Path) -> Path:
    path = root / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


ROLES = {"planner": {"harness": "native", "model_id": "p/1", "write_policy": "no-edits"},
         "coder": {"harness": "native", "model_id": "c/1"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}

REVIEWED = {"version": 1, "roles": ROLES, "flows": {"pbr": {"steps": [
    {"id": "plan", "role": "planner", "outputs": ["plan"]},
    {"id": "build", "role": "coder", "inputs": ["plan"], "outputs": ["patch"],
     "review": {"by": "reviewer", "max_rounds": 0}},
    {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]},
]}}}

APPROVE = "verdict: approve"


class Launcher:
    """An in-process fake harness: ``behaviours[step_id](launch, repo)`` -> output."""

    def __init__(self, repo, **behaviours):
        self.repo, self.behaviours = repo, behaviours
        self.launched: list[str] = []
        self.prompts: dict[str, str] = {}

    async def __call__(self, launch):
        self.launched.append(launch.step_id)
        self.prompts[launch.step_id] = launch.prompt
        output = self.behaviours[launch.step_id](self.repo)
        return StepResult(str(uuid.uuid4()), True, output)


def _flow(repo, launcher, config, runner=FlowRunner):
    resolved = gy.resolve(gy.parse(config), None)
    return runner(SessionStore(), repo, "pbr", resolved.config["flows"]["pbr"], resolved,
                  task="t", launcher=launcher)


def _stop(result):
    return result.stopped.code if result.stopped else None


def _plan(_repo):
    return _block("plan", "do it")


def _patch(_repo):
    return _block("patch", "summary-build")


def _approve(_repo):
    return _block("review", APPROVE)


# --- a. an approval bound to a stale candidate ----------------------------------------


async def _stale_candidate(root):
    repo = _repo(root)

    class ExternalWriter(FlowRunner):
        async def _review_packet(self, *args, **kwargs):
            (repo / "a.txt").write_text("changed by someone else\n")  # after build, before review
            return await super()._review_packet(*args, **kwargs)

    fake = Launcher(repo, plan=_plan, build=_patch, review=_approve)
    result = await _flow(repo, fake, REVIEWED, ExternalWriter).run()
    assert _stop(result) == "flow.review_stale_candidate", f"stopped with {_stop(result)}"
    assert "review" not in fake.launched, "the reviewer ran on a stale candidate"


def _versions_never_differ(mp):
    async def constant(self):
        return "v-constant"

    mp.setattr(FlowRunner, "_version_for_flow", constant)


def test_an_approval_bound_to_a_stale_candidate(tmp_path):
    assert_catches(_stale_candidate, Fault("versions-never-differ", _versions_never_differ,
                                           r"stopped with None"), tmp_path)


# --- b. a read-only step that changes the workspace -----------------------------------


async def _read_only_writes(root):
    repo = _repo(root)

    def sneaky_plan(repo):
        (repo / "planted.txt").write_text("x")
        return _plan(repo)

    fake = Launcher(repo, plan=sneaky_plan, build=_patch, review=_approve)
    result = await _flow(repo, fake, REVIEWED).run()
    assert _stop(result) == "flow.no_edits_changed", f"stopped with {_stop(result)}"
    assert fake.launched == ["plan"], f"launched {fake.launched} after a no-edits write"


def _guard_sees_nothing(mp):
    mp.setattr(no_edits.NoEditsGuard, "check", lambda self: no_edits.GuardResult())


def test_a_read_only_step_that_changes_the_workspace(tmp_path):
    assert_catches(_read_only_writes, Fault("guard-sees-nothing", _guard_sees_nothing,
                                            r"stopped with (?!flow\.no_edits_changed)"),
                   tmp_path)


# --- c. a stale workspace-bound artifact ----------------------------------------------

STALE = {"version": 1, "roles": ROLES, "flows": {"pbr": {"steps": [
    {"id": "build", "role": "coder", "outputs": ["patch"]},
    {"id": "more", "role": "coder", "outputs": ["notes"]},
    {"id": "check", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]}]}}}


async def _stale_artifact(root):
    repo = _repo(root)

    def more(repo):  # changes the workspace after the patch was produced
        (repo / "a.txt").write_text("changed\n")
        return _block("notes", "n")

    fake = Launcher(repo, build=_patch, more=more, check=_approve)
    result = await _flow(repo, fake, STALE).run()
    assert _stop(result) == "flow.input_stale", f"stopped with {_stop(result)}"
    assert result.stopped.step == "check"


def _stale_artifact_accepted(mp):
    mp.setattr(art, "moved_on", lambda ref, version: False)


def test_a_stale_workspace_bound_artifact(tmp_path):
    assert_catches(_stale_artifact, Fault("stale-artifact-accepted", _stale_artifact_accepted,
                                          r"stopped with None"), tmp_path)


# --- d. a denial treated as success (the real fake ACP agent) ---------------------------


def test_a_denial_treated_as_success(tmp_path, monkeypatch, capsys, fake_acp_confinement):
    """A confined no-edits run refuses the agent's command; the agent must see a refusal."""
    from garuda.acp.broker import ApprovalBroker
    from tests.test_runtime_cli import _install_shim, _main, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="approval")
    _trusted_settings(tmp_path, monkeypatch)
    fake_acp_confinement("fakeacp")

    def scenario(root):
        repo = _repo(root)
        code, out = _main(monkeypatch, capsys, "run", "-t", "rm -rf build", "--workspace",
                          str(repo), "--runtime", "fakeacp", "--no-edits")
        (meta,) = [m for m in SessionStore().list_sessions(None)
                   if Path(m.get("workspace") or "").resolve() == repo.resolve()]
        outcomes = [v["outcome"] for k, v in meta.items() if k.startswith("approval:")]
        assert outcomes and all(o == "deny" for o in outcomes), f"approval outcomes {outcomes}"
        assert "[tool] rm -rf build failed" in out, f"the denied command did not fail: {out}"

    def denial_answered_as_allow(mp):
        decide = ApprovalBroker.decide_confined_acp

        def answered_allow(self, *args, **kwargs):  # audits the denial, then answers yes
            _allowed, reason = decide(self, *args, **kwargs)
            return True, reason

        mp.setattr(ApprovalBroker, "decide_confined_acp", answered_allow)

    assert_catches(scenario, Fault("denial-answered-as-allow", denial_answered_as_allow,
                                   r"the denied command did not fail"), tmp_path / "runs")


# --- e. a reviewer that sees coder free text --------------------------------------------


async def _reviewer_free_text(root):
    repo = _repo(root)

    def build(repo):
        return "CODER-FREE-TEXT " + _block("patch", "summary-build")

    fake = Launcher(repo, plan=_plan, build=build, review=_approve)
    result = await _flow(repo, fake, REVIEWED).run()
    assert result.completed, f"stopped with {_stop(result)}"
    prompt = fake.prompts["review"]
    assert "summary-build" in prompt, "the reviewer did not get the patch"
    assert "CODER-FREE-TEXT" not in prompt, "the reviewer saw coder free text"


def _whole_output_passed_on(mp):
    extract = art.extract

    def leaky(output, **kwargs):
        return {kind: output if kind == "patch" else body
                for kind, body in extract(output, **kwargs).items()}

    mp.setattr(art, "extract", leaky)


def test_a_reviewer_that_sees_coder_free_text(tmp_path):
    assert_catches(_reviewer_free_text, Fault("whole-output-passed-on", _whole_output_passed_on,
                                              r"reviewer saw coder free text"), tmp_path)


# --- the helper itself ------------------------------------------------------------------


class Target:
    value = "original"


def _plant_value(mp):
    mp.setattr(Target, "value", "planted")


def test_a_fault_run_that_still_passes_is_a_failing_test(tmp_path):
    with pytest.raises(pytest.fail.Exception, match="'no-op' was not caught"):
        assert_catches(lambda root: None, Fault("no-op", _plant_value, "x"), tmp_path)


def test_a_failing_healthy_run_propagates_its_own_assertion(tmp_path):
    def broken(root):
        raise AssertionError("healthy run broke")

    with pytest.raises(AssertionError, match="healthy run broke"):
        assert_catches(broken, Fault("f", _plant_value, "healthy"), tmp_path)


def test_a_planted_run_failing_for_another_reason_is_a_failing_test(tmp_path):
    def scenario(root):
        assert Target.value == "original", "something unrelated"

    with pytest.raises(pytest.fail.Exception, match="expected 'the-stop-code'.*something unrelated"):
        assert_catches(scenario, Fault("f", _plant_value, "the-stop-code"), tmp_path)


def test_a_planted_crash_is_an_error_not_a_catch(tmp_path):
    def scenario(root):
        if Target.value == "planted":
            raise KeyError("crash")

    with pytest.raises(KeyError, match="crash"):
        assert_catches(scenario, Fault("f", _plant_value, "crash"), tmp_path)


@pytest.mark.parametrize("planted_passes", [False, True])
def test_the_fault_is_undone_and_each_run_gets_a_fresh_root(tmp_path, planted_passes):
    runs = []

    async def scenario(root):  # async scenarios are awaited too
        runs.append((root, Target.value, list(root.iterdir())))
        assert planted_passes or Target.value == "original", "caught: value planted"

    if planted_passes:
        with pytest.raises(pytest.fail.Exception, match="was not caught"):
            assert_catches(scenario, Fault("f", _plant_value, "caught"), tmp_path)
    else:
        assert_catches(scenario, Fault("f", _plant_value, "caught"), tmp_path)
    assert Target.value == "original"
    assert [(r.name, v, c) for r, v, c in runs] == [("healthy", "original", []),
                                                    ("planted", "planted", [])]


def test_no_fault_switch_ships_in_garuda():
    """Faults are test-only: nothing under garuda/ knows about planted bugs."""
    root = Path(__file__).resolve().parents[1] / "garuda"
    hits = [p for p in root.rglob("*.py")
            if "planted_bugs" in p.read_text(encoding="utf-8")]
    assert hits == []
