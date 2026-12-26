"""A flow for a fork's pull request runs only when all of it runs in Docker (#1280).

A stub launcher stands in for the agents, and the preflight is a stand-in too, except in
the one test that needs a real Docker.
"""

import asyncio
import json
import os
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import docker_only
from garuda.flows.engine import FlowStopped, StepResult
from garuda.flows.service import FlowExecutionService
from garuda.workspace.confined_acp import ConfinementRefused
from tests.planted_bugs import Fault, assert_catches
from tests.test_confined_acp import IMAGE, ROOT, _settings, needs_docker
from tests.test_flows import _block, _git

RECORD = {"name": "t", "event": "e", "key": "k", "source": "github", "summary": "s",
          "docker_only": True}
ROLES = ("roles:\n"
         "  reader: {harness: fakeacp, permissions: readonly}\n"
         "  second: {harness: fakeacp, permissions: readonly}\n"
         "  writer: {harness: fakeacp, permissions: smart}\n"
         "  local: {harness: native, model_id: m/1, permissions: readonly}\n"
         "  spare: {harness: fakeacp, permissions: readonly, fallback: [{harness: fakeacp}]}\n")
IMAGE_SET = "harnesses:\n  fakeacp: {confinement: {image: 'some:image'}}\n"
READ = "{id: look, role: reader, write_policy: no-edits, outputs: [notes]}"


@pytest.fixture
def repo(tmp_path):
    _settings()
    path = tmp_path / "repo"
    path.mkdir()
    for args in (("init", "-q"), ("config", "user.name", "t"), ("config", "user.email", "t@t")):
        _git(path, *args)
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


def configure(*steps, harnesses=IMAGE_SET, more="") -> None:
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(f"version: 1\n{ROLES}{harnesses}{more}flows:\n  f:\n    steps:\n"
                              + "".join(f"      - {step}\n" for step in steps))


class Host:
    """What a flow would launch, and the images that were proved before it."""

    def __init__(self, monkeypatch, refuse=False):
        self.launched, self.proved, self.refuse = [], [], refuse
        monkeypatch.setattr("garuda.flows.launch.launch_step", self.launch)
        monkeypatch.setattr(docker_only, "preflight", self.preflight)

    async def launch(self, launch):
        self.launched.append(launch.step_id)
        return StepResult("0" * 8 + "-0000-4000-8000-" + "0" * 12, True, _block("notes", "looked"))

    def preflight(self, workspace, confinement):
        assert not self.launched
        self.proved.append((str(workspace), confinement.image))
        if self.refuse:
            raise ConfinementRefused("Docker is not available")


def run(repo, record=RECORD, checks=()):
    return asyncio.run(FlowExecutionService().run("f", "Look.", str(repo), checks=checks,
                                                  trigger=record))


def test_a_read_only_flow_with_an_image_runs(repo, monkeypatch):
    host = Host(monkeypatch)
    configure(READ)
    assert run(repo).flow.stopped is None
    assert host.launched == ["look"] and host.proved == [(str(repo.resolve()), "some:image")]


def test_a_review_by_two_confined_roles_passes_the_check(repo, monkeypatch):
    host = Host(monkeypatch)
    configure("{id: both, parallel: [reader, second], outputs: [findings]}")
    monkeypatch.setattr("garuda.workspace.confined_acp.preflight", lambda *a: None)
    run(repo)
    assert host.proved == [(str(repo.resolve()), "some:image")]
    assert sorted(host.launched) == ["both:reader", "both:second"]


@pytest.mark.parametrize("steps, options, why", [
    ([READ.replace("reader", "local")], {}, "role local runs on this computer"),
    (["{id: look, role: writer, outputs: [patch]}"], {}, "role writer may edit files"),
    ([READ, "{id: fix, role: writer, inputs: [notes], outputs: [patch]}"], {}, "role writer"),
    ([READ.replace("reader", "spare")], {}, "role spare has a fallback"),
    ([READ], {"harnesses": "harnesses:\n  fakeacp: {readonly_without_docker: copy}\n"},
     "confinement.image is not set"),
    ([READ], {"harnesses": ""}, "confinement.image is not set"),
    (["{id: both, parallel: [reader, local], outputs: [findings]}"], {}, "role local"),
    (["{id: test, check: {run: 'touch ran'}}"], {}, "step test is of a kind"),
    (["{id: d, outputs: [notes, summary], delegate: {lead: reader, worker: second}}"], {},
     "step d is of a kind"),
])
def test_anything_that_runs_on_this_computer_refuses_the_whole_flow(repo, monkeypatch, steps,
                                                                    options, why):
    from garuda.config.agent_home import global_settings_path

    with global_settings_path().open("a") as settings:
        settings.write("flows: {branching: true, check_steps: true}\n")
    host = Host(monkeypatch)
    configure(*steps, **options)
    with pytest.raises(FlowStopped, match="flow.docker_required") as refused:
        run(repo)
    assert why in str(refused.value)
    assert host.launched == [] and not (repo / "ran").exists()
    assert SessionStore().list_sessions() == []


def test_a_docker_that_does_not_answer_refuses(repo, monkeypatch):
    host = Host(monkeypatch, refuse=True)
    configure(READ)
    with pytest.raises(FlowStopped, match="flow.docker_required.*Docker is not available"):
        run(repo)
    assert host.launched == []


def test_a_check_on_the_host_refuses():
    class Check:
        def __init__(self, mode):
            self.mode = mode

    class Runner:
        steps = ()

    class Request:
        checks = (Check("docker"), Check("host"))

    with pytest.raises(FlowStopped, match="one of its checks runs on this computer"):
        docker_only.require_docker(Runner, Request)
    Request.checks = Request.checks[:1]
    docker_only.require_docker(Runner, Request)


def resumed(root: Path) -> None:
    """A stopped flow of a fork is checked again on resume, with the settings of then."""
    root.mkdir(exist_ok=True)
    with pytest.MonkeyPatch.context() as mp:
        for name in ("SESSIONS_DIR", "LEASES_DIR"):
            mp.setenv(f"GARUDA_{name}", str(root / name))
        repo = root / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        (repo / "a").write_text("a")
        _git(repo, "add", ".")
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
        host = Host(mp)

        async def fails(launch):
            return StepResult("0" * 8 + "-0000-4000-8000-" + "0" * 12, False, "")

        mp.setattr("garuda.flows.launch.launch_step", fails)
        configure(READ)
        flow = run(repo).flow
        assert flow.stopped is not None and len(host.proved) == 1
        mp.setattr("garuda.flows.launch.launch_step", host.launch)
        host.refuse = True
        try:
            asyncio.run(FlowExecutionService().resume(flow.flow_session))
        except FlowStopped as exc:
            assert exc.code == docker_only.CODE
        assert host.launched == [], "it went on without Docker"


def test_a_resume_is_checked_again(tmp_path):
    _settings()

    def forget(mp):
        load = SessionStore.load_meta
        mp.setattr(SessionStore, "load_meta", lambda self, session: {
            k: v for k, v in load(self, session).items() if k != "trigger"})

    assert_catches(resumed, Fault("record ignored", forget, "without Docker"), tmp_path)


def test_every_other_flow_is_as_before(repo, monkeypatch):
    host = Host(monkeypatch, refuse=True)
    configure(READ.replace("reader", "local"))
    record = {k: v for k, v in RECORD.items() if k != "docker_only"}
    assert run(repo, record).flow.stopped is None and run(repo, None).flow.stopped is None
    assert host.proved == []


@needs_docker
def test_the_agent_of_a_forks_flow_really_runs_in_docker(repo, tmp_path):
    """The real preflight and container; the fake agent tries to write to the workspace."""
    configure(READ, harnesses=f"""harnesses:
  fakeacp:
    confinement:
      image: {IMAGE}
      command: [python, {ROOT}/garuda/acp/fake_agent.py, --profile, probe-writes]
      mounts: [{ROOT}/garuda/acp]
""")
    before = (repo / "a.txt").read_bytes()
    result = run(repo)
    steps = [m for m in SessionStore().list_sessions() if m.get("confinement")]
    assert [m["confinement"]["image"] for m in steps] == [IMAGE], json.dumps(str(result.flow.stopped))
    assert (repo / "a.txt").read_bytes() == before and sorted(os.listdir(repo)) == [".git", "a.txt"]
