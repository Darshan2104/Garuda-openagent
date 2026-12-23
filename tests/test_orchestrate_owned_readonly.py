"""Read-only roles on an external harness in checked and dashboard runs of an
``orchestrate`` step (#1253): each runs in Docker, and its session is closed only when its
probe's and its run's containers are proved gone, as a plain read-only step's is.

The first tests script the owned launcher. The next ones run real owned workers on the fake
ACP agent behind a stand-in ``docker`` client (``tests/docker_stand_in.py``). The tests that
take ``docker`` also run on a real daemon with ``GARUDA_LIVE_OWNED_DOCKER=1`` and the image
``garuda-owned-acp-fixture:local`` (docs/development/development.md); they remove only the
containers their own flows recorded.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import crash, engine, launches, orchestrate, orchestrate_owned
from garuda.flows.engine import FlowStopped, StepResult
from garuda.flows.launch import launch_step
from garuda.runtime.owned_role import StepInterrupted
from tests import docker_stand_in
from tests import test_web_flow_delegate_edit as web
from tests.test_flow_delegate_edit import _files
from tests.test_flow_owned_delegate_edit import _closure
from tests.test_flow_owned_orchestrate import (
    CHECK,
    Owned,
    _combines,
    _flow_id,
    _held,
    _install,
    _journal,
    _receipts,
    _resume,
    _rows,
    _run,
    _until,
    wait_sessions_gone,
)
from tests.test_flow_sigterm_recover import _cli, _holdings_free
from tests.test_orchestrate_combined import OWNED_KINDS, _owned_runner
from tests.test_orchestrate_loop import (  # noqa: F401 - repo is a fixture
    STEP,
    _block,
    _summary,
    _task,
    _tasks,
    repo,
    switched_on,
)
from tests.test_orchestrate_readonly import API, COPY, IMAGE, LOOK, SCOUT, SPELLINGS, _setup
from tests.test_orchestrate_review import APPROVE, CHANGES
from tests.test_roles import REPO
from tests.test_web_flow_delegate import claude_cli  # noqa: F401 - autouse: a stub claude CLI

dashboard = web.dashboard  # the fixture
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

PLANS = _tasks(LOOK, API)


def _confined(session):
    return {"backend": "docker", "absent": [f"garuda-role-{session}-probe",
                                            f"garuda-role-{session}-run"]}


def _config():
    """A read-only lead and agent on Claude in Docker, beside a coder that edits."""
    return _setup(lead=SCOUT, claude=IMAGE)


async def _look(launch, session, *, confinement=None):
    """What a read-only session's worker returns: with its containers' absence, or with
    ``confinement`` instead."""
    closure = _closure(launch, session)
    closure["confinement"] = _confined(session) if confinement is None else confinement
    label = launch.step_id.partition(":")[2]
    reply = {"lead-1": PLANS, "lead-2": _summary("done")}.get(label, _block("notes", "looked"))
    return StepResult(session, True, reply, closure)


async def _edit_api(launch, session):
    (Path(launch.workspace) / "src/api/a.py").write_text("a = 2\n")
    return StepResult(session, True, _block("notes", "edited"), _closure(launch, session))


def _script(**extra):
    return Owned(**{"lead_1": _look, "r1_look": _look, "r1_api": _edit_api, "lead_2": _look, **extra})


# --- the proof ----------------------------------------------------------------------------------


@linux
async def test_a_checked_run_holds_read_only_and_editing_agents_in_one_round(repo, monkeypatch):
    launcher = _script()
    _install(monkeypatch, launcher, _config())
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    assert SessionStore().load_meta(flow.flow_session)["state"]["verification"]["status"] == "passed"
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    (receipt,) = _receipts(flow.flow_session)
    assert {c["label"]: c["closure"].get("confinement") for c in receipt["closures"]} == {
        c["label"]: None if c["label"] == "r1-api" else _confined(c["session_id"])
        for c in receipt["closures"]}
    assert {r["label"]: r.get("contained") for r in _rows(flow.flow_session)
            if r["event"] == "launch"} == {"lead-1": True, "r1-look": True, "r1-api": None,
                                           "lead-2": True}


WRONG = {"none": lambda sid: {}, "no run container": lambda sid: {
             "backend": "docker", "absent": [f"garuda-role-{sid}-probe"]},
         "another session's": lambda sid: _confined("other"),
         "not docker": lambda sid: {**_confined(sid), "backend": "copy"}}


@linux
@pytest.mark.parametrize("label", ["lead-1", "r1-look", "lead-2"])
@pytest.mark.parametrize("wrong", WRONG)
async def test_containers_not_proved_gone_quarantine_and_apply_nothing(
        repo, monkeypatch, label, wrong):
    async def unproved(launch, session):
        return await _look(launch, session, confinement=WRONG[wrong](session))

    launcher = _script(**{label: unproved})
    _install(monkeypatch, launcher, _config())
    before = _files(repo)
    flow = await _run(repo)
    assert flow.stopped.code == "flow.cleanup_unproved" and "container" in str(flow.stopped)
    assert SessionStore().load_meta(flow.flow_session)["flow_state"] == "quarantined"
    assert _files(repo) == before and _combines(flow.flow_session) == []
    assert _receipts(flow.flow_session) == [] and _journal(flow.flow_session) == [("intent", 1)]
    assert label not in {r["label"] for r in _rows(flow.flow_session) if r["event"] == "closure"}
    (held,) = _held(flow.flow_session)
    assert held.quarantined
    ran = len(launcher.launches)
    with pytest.raises(FlowStopped) as stopped:
        await _resume(flow.flow_session)
    assert stopped.value.code == crash.UNSETTLED and len(launcher.launches) == ran


def _stopped_look(started, *, proved):
    async def session(launch, sid):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            closure = _closure(launch, sid, outcome="cancelled")
            if proved:
                closure["confinement"] = _confined(sid)
            raise StepInterrupted(StepResult(sid, False, "", closure, error="stopped")) from None
    return session


async def _stop_when(monkeypatch, repo, launcher, started):
    _install(monkeypatch, launcher, _config())
    task = asyncio.create_task(_run(repo))
    await asyncio.wait_for(started.wait(), 30)
    await _until(lambda: any(r["event"] == "task" and r["id"] == "r1-api"
                             for r in _rows(launcher.launches[0].flow_session)))
    task.cancel()
    return task


@linux
async def test_a_stop_settles_with_the_containers_gone_and_the_resume_keeps_the_rest(
        repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(r1_look=_stopped_look(started, proved=True))
    flow = await (await _stop_when(monkeypatch, repo, launcher, started))
    assert flow.stopped.code == engine.INTERRUPTED_STOP
    launcher.table["r1-look"], ran = _look, len(launcher.launches)
    flow = await _resume(flow.flow_session)
    assert flow.completed, flow.stopped
    assert launcher.labels(ran) == ["r1-look", "lead-2"]


@linux
async def test_a_stop_with_a_container_not_proved_gone_never_settles(repo, monkeypatch):
    started = asyncio.Event()
    launcher = _script(r1_look=_stopped_look(started, proved=False))
    before = _files(repo)
    task = await _stop_when(monkeypatch, repo, launcher, started)
    with pytest.raises((asyncio.CancelledError, FlowStopped)):
        raise (await task).stopped
    flow_id = launcher.launches[0].flow_session
    assert _receipts(flow_id) == [] and _files(repo) == before
    with pytest.raises(FlowStopped):
        await _resume(flow_id)


@linux
async def test_the_receipt_and_its_reuse_are_bound_to_the_containers_absence(repo, monkeypatch):
    seen = {}
    real = orchestrate_owned.check_receipt

    def check(runner, receipt, step, attempt, **kw):
        real(runner, receipt, step, attempt, **kw)

        def code(change):
            bad = json.loads(json.dumps(receipt))
            change(bad)
            try:
                real(runner, bad, step, attempt, **kw)
            except FlowStopped as stop:
                return stop.code

        def drop(receipt):
            next(c for c in receipt["closures"] if c["label"] == "r1-look")["closure"].pop("confinement")

        def call_it_an_edit(receipt):  # the configuration still says it is read-only
            drop(receipt)
            receipt["agent_role_plans"]["scout"].update(permissions="auto")

        seen.update(dropped=code(drop), renamed=code(call_it_an_edit),
                    unrecorded=code(lambda r: r.pop("agent_role_plans")))
        seen["reused"] = orchestrate_owned.proved_sessions([receipt], STEP, 2)
        drop(receipt)
        seen["then"] = orchestrate_owned.proved_sessions([receipt], STEP, 2)
        raise FlowStopped("flow.evidence_incomplete", "seen", step=STEP)

    monkeypatch.setattr(orchestrate_owned, "check_receipt", check)
    _install(monkeypatch, _script(), _config())
    try:
        await _run(repo)
    except FlowStopped:
        pass
    assert (seen["dropped"], seen["renamed"], seen["unrecorded"]) == (
        "flow.cleanup_unproved", "flow.cleanup_unproved", "flow.evidence_incomplete")
    assert sorted(seen["reused"].values()) == ["lead-1", "lead-2", "r1-api", "r1-look"]
    assert sorted(seen["then"].values()) == ["lead-1", "lead-2", "r1-api"]


def test_a_dead_owners_closure_without_its_containers_absence_is_left_out(tmp_path, monkeypatch):
    owner = {"pid": 7, "identity": "i", "pgid": 7, "epoch": 1}

    def closed(label, sid, **more):
        return {"event": "closure", "attempt": 1, "label": label, "session_id": sid, "closure": {
            "session_id": sid, "parent_id": "f", "step_id": f"{STEP}:{label}", "attempt": 1,
            "parent_owner": owner, "process": {
                "outcome": "exited", "cleanup": {"backend": "linux-subreaper", "echild": True}}, **more}}

    rows = [{"event": "launch", "attempt": 1, "label": label, "contained": True}
            for label in ("lead-1", "r1-look")]
    rows += [{"event": "launch", "attempt": 1, "label": "r1-api"}, closed("r1-api", "s3"),
             closed("lead-1", "s1", confinement=_confined("s1")), closed("r1-look", "s2")]
    monkeypatch.setattr(orchestrate_owned, "_attempt_rows", lambda *a: ({"base": "t"}, rows))
    monkeypatch.setattr(orchestrate_owned, "crash_sessions", lambda *a: ([], None))
    monkeypatch.setattr("garuda.flows.combine.capture_base", lambda *a: SimpleNamespace(tree="t"))
    runner = SimpleNamespace(dir=tmp_path, workspace=str(tmp_path), flow_session="f")
    fields = orchestrate_owned.crash_fields(runner, {"id": STEP}, 1, {"parent_owner": owner})
    assert sorted(c["label"] for c in fields["closures"]) == ["lead-1", "r1-api"]


# --- the tier -----------------------------------------------------------------------------------


@pytest.mark.parametrize("fields", OWNED_KINDS, ids=["checked", "dashboard"])
@pytest.mark.parametrize("claude", [IMAGE, {**COPY, **IMAGE}], ids=["image", "both"])
@pytest.mark.parametrize("spelling", SPELLINGS, ids=["permissions", "write-policy"])
def test_an_owned_run_admits_a_read_only_member_with_an_image(repo, fields, claude, spelling):
    role = {"harness": "claude", **spelling}
    runner = _owned_runner(repo, _setup(lead=role, scout=role, claude=claude), fields)
    assert orchestrate.run_refusal(runner) is None
    plans = orchestrate.session_plans(runner, runner.steps[0])
    assert {name: orchestrate.needs_container(plan) for name, plan in plans.items()} == {
        "boss": True, "scout": True, "coder": False}


@pytest.mark.parametrize("claude", [COPY, {}], ids=["separated", "neither"])
def test_the_refusal_without_an_image_names_it_and_not_the_tier_without_docker(repo, claude):
    code, message = orchestrate.run_refusal(_owned_runner(repo, _setup(claude=claude), OWNED_KINDS[0]))
    assert code == orchestrate.UNSUPPORTED_STOP
    assert "set harnesses.claude.confinement.image" in message
    assert "readonly_without_docker: copy does not apply" in message


def test_the_docker_tier_is_part_of_the_resume_context(repo):
    runner = _owned_runner(repo, _setup(claude=IMAGE), OWNED_KINDS[0])
    step = runner.steps[0]
    plans = orchestrate.session_plans(runner, step)
    work = orchestrate._Orchestration(runner, step, [], attempt=1, plans=plans)
    work.base0 = SimpleNamespace(tree="t")
    owned = work.context_digest()
    work.owned = False  # the same step as a plain run records it: unchanged by #1253
    assert work.context_digest() != owned
    runner = _owned_runner(repo, _setup(scout=SCOUT | {"permissions": "smart"}), OWNED_KINDS[0])
    plans = orchestrate.session_plans(runner, runner.steps[0])
    work = orchestrate._Orchestration(runner, runner.steps[0], [], attempt=1, plans=plans)
    work.base0 = SimpleNamespace(tree="t")
    editing = work.context_digest()
    work.owned = False
    assert work.context_digest() == editing


@pytest.mark.parametrize("claude, named", [(IMAGE, True), (COPY, False), ({}, False)])
def test_the_unchecked_edit_advice_names_a_checked_run_only_with_an_image(claude, named):
    from garuda.config import flow_advice

    config = gy.parse(_setup(claude=claude))
    item = next(i for i in flow_advice.advise(
        "solve", config["flows"]["solve"], roles=config["roles"], external_roles=set(),
        checks_configured=False, protections_on=True, harnesses=config["harnesses"])
        if i["code"] == "advice.edit_unchecked")
    assert ("--check" in item["detail"]) is named and ("checks:" in item["fix"]) is named


# --- real owned workers ------------------------------------------------------------------------

#: The agent of every role, on the host and in a container: known by its prompt alone, and
#: stateless, since a container writes nothing. While ``hold-<part>`` exists it never answers.
AGENT = '''
import sys, time
from pathlib import Path
sys.path.insert(0, {repo!r})
from garuda.acp import fake_agent as fake
root = Path({root!r})
REPLIES = {replies!r}

def handle(profile, call_id, params, **_kw):
    text = fake._prompt_text(params.get("prompt"))
    code = Path("src/api/a.py")
    if "lead of orchestrate step" in text:
        part = "lead-1" if "this is lead turn 1 " in text else "lead-2"
    elif "do look" in text:
        part = "look"
    elif "do api" in text:
        part = "api"
    else:
        part = "approve" if "a = 3" in code.read_text() else "changes"
    while (root / ("hold-" + part)).exists():
        time.sleep(.05)
    reply = REPLIES[part]
    if part == "api":
        code.write_text("a = 3\\n" if "a = 2" in code.read_text() else "a = 2\\n")
    elif part == "look":
        try:
            if {isolated!r}:
                Path("src/api/stray.py").write_text("x = 1\\n")
            reply = reply.replace("SEEN", "wrote")
        except OSError as exc:
            reply = reply.replace("SEEN", "write refused")
    fake._update(params.get("sessionId", ""), {{"sessionUpdate": "agent_message_chunk",
                                                "content": fake._text(reply)}})
    fake._result(call_id, {{"stopReason": "end_turn"}})

fake._handle_prompt = handle
raise SystemExit(fake.main(["--profile", "success"]))
'''

LIVE_IMAGE = "garuda-owned-acp-fixture:local"


class Docker:
    """The client the flows use (a real one when ``state`` is None) and the containers
    their own records name."""

    def __init__(self, root: Path, state: Path | None):
        self.root, self.state = root, state

    def _ls(self, name, *filters):
        done = subprocess.run(["docker", "container", "ls", "--all", "--quiet", "--no-trunc",
                               "--filter", f"name=^/{name}$", *filters],
                              capture_output=True, text=True, check=True)
        return done.stdout.split()

    def recorded(self):
        return [name for path in (SessionStore().root / "owned-docker").glob("*/intent.json")
                for name in json.loads(path.read_text())["names"].values()]

    def left(self):
        """The recorded containers that still exist, running or not."""
        return sorted(name for name in self.recorded() if self._ls(name))

    def runs(self, flow_id, label):
        record = launches.read(engine.flow_dir(SessionStore(), flow_id), f"{STEP}:{label}", 1)
        return bool(record and record.get("phase") == "active" and self._ls(
            f"garuda-role-{record['session_id']}-run", "--filter", "status=running"))

    def configure(self, *, image=None, flow="solve", step=STEP, review=False, write=None, **roles):
        """A lead and a scout that are read-only, a coder that edits, all on the fake agent."""
        from garuda.acp.fake_agent import MODE_AUTHORITY

        script = self.root / "agent.py"
        look = _task("look", "scout", [], task="do look")
        script.write_text(AGENT.format(
            repo=str(REPO), root=str(self.root), isolated=self.state is None, replies={
                "lead-1": _tasks(look, _task("api", "coder", ["src/api"], task="do api")),
                "lead-2": _summary("done"), "look": _block("notes", "status: SEEN"),
                "api": _block("notes", "edited"), "changes": _block("review", CHANGES),
                "approve": _block("review", APPROVE)}))
        Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(yaml.safe_dump({
            "runtimes": [{"runtime_id": name, "kind": "acp", "modes": MODE_AUTHORITY,
                          "command": [sys.executable, str(script)], "version": "1"}
                         for name in ("fakeorch", "fakerev", "fakegone")],
            "capacity": {"fakeorch": 3, "fakerev": 1}, "flows": {"orchestrate": True}}))
        confinement = {"image": LIVE_IMAGE}
        if self.state is None:  # this checkout's agent, on the image's own Python
            confinement.update(command=["python", str(script)], mounts=[str(self.root), str(REPO)])
        readonly = {"harness": "fakeorch", "permissions": "readonly"}
        solve = {"id": step, "orchestrate": {"lead": "boss", "agents": {
            "scout": "Reads.", "coder": "Writes."}}}
        steps = [solve]
        found = {"boss": readonly, "scout": readonly,
                 "coder": {"harness": "fakeorch", "permissions": "auto"}, **roles}
        if review:
            solve["review"] = {"by": "reviewer", "max_rounds": 1}
            steps.append({"id": "review", "role": "reviewer", "inputs": ["summary"],
                          "outputs": ["review"]})
            found["reviewer"] = {"harness": "fakerev", "write_policy": "no-edits"}
        config = {"version": 1, "roles": {k: dict(v) for k, v in found.items()},
                  "harnesses": {
                      "fakeorch": {"confinement": {**confinement, **({"image": image} if image else {})}},
                      "fakerev": {"confinement": dict(confinement)},
                      "fakegone": {"confinement": {**confinement, "image": docker_stand_in.MISSING}}},
                  "flows": {flow: {"steps": steps}}}
        if write is not None:
            write(config)
        else:
            gy.user_path().parent.mkdir(parents=True, exist_ok=True)
            gy.user_path().write_text(gy.dump(gy.parse(config)))


def _docker(kind, tmp_path, monkeypatch):
    root = tmp_path / "agent"
    root.mkdir()
    found = Docker(root, docker_stand_in.install(root, monkeypatch) if kind == "stand-in" else None)
    yield found
    if found.state is None:
        # After the assertions: only the containers this test's own flows recorded.
        for name in found.left():
            subprocess.run(["docker", "rm", "--force", name], check=False, capture_output=True)


LIVE = pytest.param("live", marks=pytest.mark.skipif(
    os.getenv("GARUDA_LIVE_OWNED_DOCKER") != "1", reason="opt-in owned Docker lifecycle"))


@pytest.fixture(params=["stand-in", LIVE])
def docker(request, tmp_path, monkeypatch):
    yield from _docker(request.param, tmp_path, monkeypatch)


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    yield from _docker("stand-in", tmp_path, monkeypatch)


def _start(repo):
    return subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.argv = ['garuda', *sys.argv[1:]]; "
         "from garuda.interfaces.main import main; main()", "flow", "run", "solve", "-t",
         "Add the export feature", "--workspace", str(repo), "--check", CHECK],
        cwd=str(repo), env=dict(os.environ, PYTHONPATH=str(REPO)), start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


def _wait(what, proc, limit=120):
    end = time.monotonic() + limit
    while not what():
        assert proc.poll() is None, proc.stdout.read()
        assert time.monotonic() < end, "it never happened"
        time.sleep(.05)


def _held_flow(repo, docker, label, part):
    """A checked flow in its own process, waiting inside ``label``'s container, its editing
    agent done when it is in that round."""
    (docker.root / f"hold-{part}").touch()
    proc = _start(repo)
    _wait(lambda: any(m.get("kind") == "flow" for m in SessionStore().list_sessions(limit=None)), proc)
    flow_id = _flow_id()
    _wait(lambda: docker.runs(flow_id, label), proc)
    if label == "r1-look":
        _wait(lambda: any(r["event"] == "task" and r["id"] == "r1-api" for r in _rows(flow_id)), proc)
    return proc, flow_id


def _proved(flow_id):
    """Every closure of a read-only session in the receipts names its containers' absence."""
    closures = [c for r in _receipts(flow_id) if r["step"] == STEP for c in r["closures"]]
    for entry in closures:
        assert entry["closure"].get("confinement") == (
            None if entry["label"] == "r1-api" else _confined(entry["session_id"])), entry
    return {entry["label"] for entry in closures}


@linux
def test_a_checked_run_in_containers_ends_with_none_left(repo, docker):
    docker.configure()
    proc = _start(repo)
    out = proc.communicate(timeout=240)[0]
    assert proc.returncode == 0, out
    flow_id = _flow_id()
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and "src/api/stray.py" not in _files(repo)
    assert SessionStore().load_meta(flow_id)["state"]["verification"]["status"] == "passed"
    assert _proved(flow_id) == {"lead-1", "r1-look", "r1-api", "lead-2"}
    assert len(docker.recorded()) == 6 and docker.left() == []
    (receipt,) = _receipts(flow_id)
    look = receipt["rounds"][0]["tasks"][0]
    assert (look["status"], look["changed"]) == ("done", [])
    notes = next(m for m in receipt["members"] if m["role"] == "r1-look")["outputs"][0]
    from garuda.flows import artifacts

    ref = artifacts.ArtifactRef.from_dict(notes)
    text = artifacts.load(engine.flow_dir(SessionStore(), flow_id), ref,
                          workspace_version=ref.workspace_version)
    assert ("write refused" in text) is (docker.state is None), text
    _holdings_free(repo, "fakeorch")


@linux
@pytest.mark.parametrize("label, part", [("lead-1", "lead-1"), ("r1-look", "look")])
def test_a_stopped_checked_run_leaves_no_container_and_resumes(repo, docker, label, part):
    docker.configure()
    proc, flow_id = _held_flow(repo, docker, label, part)
    try:
        proc.send_signal(signal.SIGTERM)
        out = proc.communicate(timeout=120)[0]
    finally:
        proc.kill()
    assert docker.left() == [], out
    (first,) = _receipts(flow_id)
    assert first["stop"]["code"] == engine.INTERRUPTED_STOP, out
    assert label in _proved(flow_id) and _files(repo)["src/api/a.py"] == "a = 1\n"
    (docker.root / f"hold-{part}").unlink()
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc == 0, out
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and docker.left() == []
    second = _receipts(flow_id)[1]
    if label == "r1-look":
        assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {
            "lead-1", "r1-api"}
    _proved(flow_id)
    _holdings_free(repo, "fakeorch")


@linux
def test_a_killed_owner_continues_only_once_its_containers_are_gone(repo, docker):
    docker.configure()
    proc, flow_id = _held_flow(repo, docker, "r1-look", "look")
    proc.kill()
    proc.wait(timeout=30)
    proc.stdout.close()
    wait_sessions_gone(engine.flow_dir(SessionStore(), flow_id))
    left = docker.left()  # the daemon's own, whatever became of its client
    assert len(left) == 1 and left[0].endswith("-run")
    (docker.root / "hold-look").unlink()
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc != 0 and crash.UNSETTLED in out and f"docker rm -f {left[0]}" in out, out
    assert _receipts(flow_id) == [] and _files(repo)["src/api/a.py"] == "a = 1\n"
    subprocess.run(["docker", "rm", "--force", left[0]], check=True, capture_output=True)
    rc, out = _cli(repo, "flow", "resume", flow_id)
    assert rc == 0, out
    first, second = _receipts(flow_id)
    assert sorted(c["label"] for c in first["closures"]) == ["lead-1", "r1-api"]
    assert {m["role"] for m in second["members"] if m.get("reused_from") == 1} == {"lead-1", "r1-api"}
    _proved(flow_id)
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and docker.left() == []
    _holdings_free(repo, "fakeorch")


@linux
async def test_a_review_round_runs_in_containers_too(repo, docker):
    docker.configure(review=True)
    flow = await _run(repo, "grep -q 'a = 3' src/api/a.py")
    assert flow.completed, flow.stopped
    assert _files(repo)["src/api/a.py"] == "a = 3\n"
    rounds = [r for r in _receipts(flow.flow_session) if r["step"] == STEP]
    assert [r["review_round"] for r in rounds] == [1, 2]
    _proved(flow.flow_session)
    assert docker.left() == []


# --- what Docker refuses, and stops while it prepares ---------------------------------------------


@linux
@pytest.mark.parametrize("why", ["no image", "no daemon", "no client"])
async def test_a_lead_docker_cannot_start_stops_the_step_and_resumes(
        repo, stand_in, monkeypatch, why):
    stand_in.configure(image=docker_stand_in.MISSING if why == "no image" else None)
    if why == "no daemon":
        (stand_in.state / "down").touch()
    path = os.environ["PATH"]
    if why == "no client":
        monkeypatch.setattr("garuda.workspace.owned_confinement.shutil.which", lambda name: None)
    flow = await _run(repo)
    assert flow.stopped.code == "workspace.readonly_unenforced", flow.stopped
    assert {"no image": f"{docker_stand_in.MISSING} is not on this host", "no daemon":
            "Docker does not answer", "no client": "Docker is not available"}[why] in str(flow.stopped)
    assert SessionStore().load_meta(flow.flow_session)["flow_state"] != "quarantined"
    assert not _held(flow.flow_session) and _files(repo)["src/api/a.py"] == "a = 1\n"
    assert [r["event"] for r in _rows(flow.flow_session) if "launch" in r["event"]] == [
        "launch", "unlaunched"]
    assert os.environ["PATH"] == path and not list(stand_in.state.glob("*.json"))
    await asyncio.to_thread(_holdings_free, repo, "fakeorch")  # it runs a loop of its own
    if why == "no daemon":
        (stand_in.state / "down").unlink()
        flow = await _resume(flow.flow_session)
        assert flow.completed, flow.stopped
        assert stand_in.left() == []


@linux
async def test_an_agent_docker_cannot_start_fails_its_task_only(repo, docker):
    docker.configure(scout={"harness": "fakegone", "permissions": "readonly"})
    flow = await _run(repo)
    assert flow.completed, flow.stopped
    (receipt,) = _receipts(flow.flow_session)
    look, api = receipt["rounds"][0]["tasks"]
    assert (look["status"], look["session_id"], api["status"]) == ("failed", None, "done")
    assert docker_stand_in.MISSING in look["reason"] and docker.left() == []


@linux
@pytest.mark.parametrize("fault", ["keep-run", "down"])
async def test_a_container_that_cannot_be_removed_quarantines(repo, stand_in, fault):
    """The session answered, and its worker tree is proved closed: that is not enough."""
    stand_in.configure()
    (stand_in.root / "hold-lead-2").touch()
    task = asyncio.create_task(_run(repo))
    await _until(lambda: any(m.get("kind") == "flow" for m in SessionStore().list_sessions(limit=None)), 60)
    flow_id = _flow_id()
    await _until(lambda: stand_in.runs(flow_id, "lead-2"), 120)
    (stand_in.state / fault).touch()
    (stand_in.root / "hold-lead-2").unlink()
    with pytest.raises(Exception) as stopped:  # noqa: B017, PT011 - the closure's own error, or its stop
        raise (await task).stopped
    assert not isinstance(stopped.value, AssertionError), stopped.value
    assert _receipts(flow_id) == [] and _combines(flow_id) == []
    assert _files(repo)["src/api/a.py"] == "a = 1\n"
    (held,) = _held(flow_id)
    assert held.quarantined and SessionStore().load_meta(flow_id)["flow_state"] != "completed"
    (stand_in.state / fault).unlink()
    assert len(stand_in.left()) == 1
    with pytest.raises(FlowStopped):
        await _resume(flow_id)


@linux
@pytest.mark.parametrize("where, settled", [("start", True), ("create", False)])
async def test_a_stop_while_the_container_is_prepared(repo, stand_in, where, settled):
    """Settled only when Docker had answered every create: one cut off may still make its
    container after a check found none, so that session stays unproved."""
    stand_in.configure()
    (stand_in.state / f"hold-{where}").touch()
    task = asyncio.create_task(_run(repo))
    await _until(lambda: (stand_in.state / f"held-{where}").exists(), 120)
    flow_id = _flow_id()
    task.cancel()
    if settled:
        flow = await task
        assert flow.stopped.code == engine.INTERRUPTED_STOP
        assert [r["event"] for r in _rows(flow_id) if "launch" in r["event"]] == ["launch", "unlaunched"]
        assert stand_in.left() == []
        (stand_in.state / f"hold-{where}").unlink()
        flow = await _resume(flow_id)
        assert flow.completed, flow.stopped
    else:
        with pytest.raises((asyncio.CancelledError, FlowStopped)):
            raise (await task).stopped
        assert _receipts(flow_id) == [] and _files(repo)["src/api/a.py"] == "a = 1\n"
        assert "unlaunched" not in {r["event"] for r in _rows(flow_id)}
    assert stand_in.left() == []


# --- the dashboard -----------------------------------------------------------------------------


@linux
@pytest.mark.parametrize("checks", [None, CHECK], ids=["unchecked", "checked"])
async def test_a_dashboard_run_in_containers(dashboard, docker, monkeypatch, checks):
    ctx, configs = dashboard, []
    docker.configure(flow=web.FLOW, step=web.STEP, review=True, write=configs.append)
    config = configs[0]
    del config["flows"][web.FLOW]["steps"][0]["review"], config["flows"][web.FLOW]["steps"][1]
    config["roles"]["coder"]["permissions"] = "smart"  # this dashboard's ceiling
    if checks:
        config["checks"] = [{"run": checks}]
    operation = await web._started(ctx, monkeypatch, launch_step, config)
    done = await web._status(ctx, operation, {"terminal", "quarantined", "uncertain"}, timeout=240)
    assert done["outcome"] == "completed", done
    assert _files(ctx.workspaces[0])["src/api/a.py"] == "a = 2\n"
    flow_id = next(m["session_id"] for m in ctx.store.list_sessions(limit=None) if m.get("kind") == "flow")
    (receipt,) = [r for r in engine.receipts(ctx.store, flow_id) if r["step"] == web.STEP]
    assert {c["label"]: c["closure"].get("confinement") for c in receipt["closures"]} == {
        c["label"]: None if c["label"] == "r1-api" else _confined(c["session_id"])
        for c in receipt["closures"]}
    assert docker.left() == []


def _plans(config):
    from garuda.runtime.roles import RolePlan

    return {name: RolePlan(name, role["harness"], "acp", permissions=role.get("permissions"),
                           harness=config["harnesses"].get(role["harness"], {}))
            for name, role in config["roles"].items()}


def _authority(config, *, max_permission="yolo"):
    from garuda.scenarios.authority import flow_authority

    resolved = gy.resolve(gy.parse(config), None)
    plan = SimpleNamespace(kind="flow", target="solve", workspace="/w", provenance={}, checks=[], options={})
    context = SimpleNamespace(kind="flow", flow=resolved.config["flows"]["solve"], resolved=resolved,
                              role_plans=_plans(config), fallback_plans={})
    return flow_authority(plan, context, max_permission=max_permission, server_epoch="",
                          backend_available=True, approval_available=True)


def test_the_preview_admits_an_image_scopes_the_role_and_keeps_the_ceiling(tmp_path, monkeypatch):
    config = _config()
    state = docker_stand_in.install(tmp_path, monkeypatch)
    authority = _authority(config)
    assert authority["can_start"], authority["diagnostics"]
    flow = authority["envelope"]["flow"]
    assert [(s["role"], s["permission"], s["no_edits"]) for s in flow["steps"]] == [
        ("boss", "readonly", True), ("scout", "readonly", True), ("coder", "auto", False)]
    # The coder is above this ceiling; the read-only roles never are.
    blocked = _authority(config, max_permission="readonly")["diagnostics"]
    assert [b["code"] for b in blocked] == ["starter.permission_exceeds_ceiling"]
    assert "coder" in blocked[0]["message"]
    assert list(state.iterdir()) == []  # a preview asks Docker nothing


def test_the_preview_refuses_an_image_without_docker(monkeypatch):
    config = _config()
    monkeypatch.setattr("shutil.which", lambda name, **_kw: None)
    codes = {d["code"] for d in _authority(config)["diagnostics"]}
    assert codes == {"workspace.readonly_unenforced"}

