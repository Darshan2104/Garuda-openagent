"""Attributed verification receipts (#158, plan task C.5)."""

import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda.core import acceptance as ac
from garuda.core.sessions import SessionStore
from garuda.runtime.session_state import finished, validate
from garuda.types import AgentResult
from tests import fake_docker


def test_cold_receipt_redaction_works_without_an_inference_transport():
    script = """
import importlib.abc, sys
sys.path.insert(0, sys.argv[1])
class NoInference(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, *args):
        if fullname == 'litellm' or fullname == 'garuda.model' or fullname.startswith('garuda.model.'):
            raise ModuleNotFoundError('inference transport unavailable')
sys.meta_path.insert(0, NoInference())
from garuda.core.acceptance import _tail
value = _tail('sk-fake-secret-123456789 result')
assert 'sk-fake-secret-123456789' not in value and 'result' in value
"""
    subprocess.run([sys.executable, "-I", "-c", script, str(Path(__file__).resolve().parents[1])],
                   check=True, capture_output=True, text=True, timeout=10)


def _repo(path: Path) -> Path:
    path.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, env=env)
    (path / "a.txt").write_text("a\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True, env=env)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=path, check=True, env=env)
    return path


@pytest.fixture
def ws(tmp_path):
    return _repo(tmp_path / "ws")


def _session(ws, *, success=True, gate=None, changed=(), state=None):
    store = SessionStore()
    sid = str(uuid.uuid4())
    store.begin(sid, task="t", model="m", agent="a", workspace=str(ws))
    result = AgentResult(success=success, final_message="", messages=[], turns=1,
                         metadata={"completion_gate": gate or {}})
    store.finish(sid, result)
    updates = {"delta_changed": list(changed)}
    if state is not None:
        updates["state"] = state
    store.update_meta(sid, updates)
    return store, sid


def _check(run, **extra):
    return {"run": run, **extra}


MATRIX = [
    # name, checks, run ok?, changed, expected verification status, code
    ("trusted pass", [(_check("true"), "user-config")], True, (), "passed", None),
    ("trusted fail", [(_check("false"), "trusted-project")], True, (), "failed", None),
    ("suggestion only", [(_check("true"), "agent-suggested")], True, (), "unavailable",
     "verification.no_trusted_check"),
    ("no check", [], True, (), "unavailable", "verification.no_trusted_check"),
    ("--check", [(_check("true"), "user-request")], True, (), "passed", None),
    ("stale code", [(_check("touch new.txt"), "user-config")], True, (), "invalidated",
     "verification.check_changed_tree"),
    ("relevant infra edit", [(_check("pytest --version"), "user-config")], True,
     ("tests/conftest.py",), "invalidated", "verification.test_infra_changed"),
    ("irrelevant infra edit", [(_check("pytest --version"), "user-config")], True,
     ("package.json",), "passed", None),
    ("runtime failure", [(_check("true"), "user-config")], False, (), "passed", None),
]


@pytest.mark.parametrize("name, checks, ok, changed, status, code", MATRIX,
                         ids=[row[0] for row in MATRIX])
def test_verification_matrix(ws, fake_pytest_cli, name, checks, ok, changed, status, code):
    store, sid = _session(ws, success=ok, gate={"verifier": True}, changed=changed)
    before = store.load_meta(sid)

    verification = ac.accept(store, sid, ws, checks)

    after = store.load_meta(sid)
    assert verification["status"] == status
    assert verification.get("code") == code
    state = validate(after["state"])
    # Outcome and self-check never move with verification, and the legacy
    # projection is untouched.
    assert state["outcome"] == before["state"]["outcome"]
    assert state["self_check"] == before["state"]["self_check"]
    assert after["status"] == before["status"] == ("success" if ok else "failed")
    assert len(after["acceptance_receipts"]) == len(checks)
    for receipt in after["acceptance_receipts"]:
        assert receipt["authority"] in ac.ACCEPTANCE + ("agent-suggested",)
        if receipt["status"] in ("passed", "failed", "void", "unverified"):
            assert receipt["fingerprint"]


def test_a_permission_refused_session_keeps_its_outcome(ws):
    refused = {**finished(success=False), "work": "stopped", "outcome": "refused"}
    store, sid = _session(ws, state=refused)
    assert ac.accept(store, sid, ws, [(_check("true"), "user-config")])["status"] == "passed"
    assert store.load_meta(sid)["state"]["outcome"] == "refused"


def test_an_authoritative_grader_verdict_stands_without_checks(ws):
    gate = {"verifier": True, "authoritative_grader_verdict": True, "self_check": "passed"}
    store, sid = _session(ws, gate=gate)
    assert store.load_meta(sid)["state"]["verification"] == {"status": "passed",
                                                             "authority": "user-config"}
    ac.accept(store, sid, ws, [])
    state = store.load_meta(sid)["state"]
    assert state["verification"]["status"] == "passed"
    assert state["self_check"] == {"status": "passed", "source": "native-completion-gate"}


def test_receipts_refuse_escapes(ws):
    store, sid = _session(ws)
    ac.accept(store, sid, ws, [(_check("true", cwd="../.."), "user-config")])
    statuses = [r["status"] for r in store.load_meta(sid)["acceptance_receipts"]]
    assert statuses == ["refused"]


@pytest.mark.parametrize("unrun", ["skipped", "refused", "cancelled"])
def test_a_check_that_did_not_run_never_lets_verification_pass(unrun):
    passed = {"authority": "user-config", "status": "passed"}
    other = {"authority": "user-config", "status": unrun}
    for receipts in ([passed, other], [other, passed], [other]):
        assert ac.verification_from(receipts)["status"] == "unavailable"


def test_a_docker_check_runs_in_a_read_only_container_not_skipped(ws, tmp_path, monkeypatch):
    """#docker-mode: `mode: docker` used to come back `skipped` with nothing run."""
    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    monkeypatch.setenv("HOST_SECRET", "sk-host-only-value")
    (ws / "sub").mkdir()
    store, sid = _session(ws)
    verification = ac.accept(store, sid, ws, [
        (_check("test -f ../a.txt && echo $FAKE_IMAGE $CI ${HOST_SECRET:-none} $(pwd)",
                mode="docker", cwd="sub", env={"CI": "1"}), "user-config"),
        (_check(["sh", "-c", "exit 3"], mode="docker", image="my-checks:1"), "user-config"),
    ])
    first, second = store.load_meta(sid)["acceptance_receipts"]
    assert first["status"] == "passed" and first["mode"] == "docker"
    assert first["image"] == ac.DEFAULT_CHECK_IMAGE
    assert f"python:3.12-slim 1 none {ws.resolve()}/sub" in first["output_tail"]
    assert first["fingerprint"]
    assert second["status"] == "failed" and second["exit_code"] == 3
    assert second["image"] == "my-checks:1"
    assert verification["status"] == "failed"
    runs = [argv for argv in fake_docker.calls(log) if argv[0] == "run"]
    assert len(runs) == 2
    argv = runs[0]
    for flag in (["--network", "none"], ["--pull", "never"], ["--read-only"],
                 ["--cap-drop", "ALL"], ["-v", f"{ws.resolve()}:/workspace:ro"],
                 ["-w", "/workspace/sub"], ["-e", "CI=1"],
                 ["--user", f"{os.getuid()}:{os.getgid()}"]):
        assert any(argv[i:i + len(flag)] == flag for i in range(len(argv))), flag
    assert argv[argv.index(ac.DEFAULT_CHECK_IMAGE) + 1:][:2] == ["sh", "-c"]
    assert not any("sk-host-only-value" in part for part in argv)
    assert runs[1][-4:] == ["my-checks:1", "sh", "-c", "exit 3"]


@pytest.mark.parametrize("image, code", [
    ("missing:1", ac.DOCKER_IMAGE_MISSING), ("down:1", ac.DOCKER_UNAVAILABLE)])
def test_a_docker_check_without_its_image_or_daemon_is_refused_never_run(
        ws, tmp_path, monkeypatch, image, code):
    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    store, sid = _session(ws)
    verification = ac.accept(store, sid, ws, [
        (_check("true"), "user-config"), (_check("true", mode="docker", image=image), "user-config")])
    receipt = store.load_meta(sid)["acceptance_receipts"][1]
    assert receipt["status"] == "refused" and receipt["code"] == code
    assert image in receipt["reason"] or "Docker" in receipt["reason"]
    assert verification["status"] == "unavailable"
    assert not [argv for argv in fake_docker.calls(log) if argv[0] == "run"]


def test_a_docker_check_without_docker_is_refused(ws, monkeypatch):
    which = shutil.which
    monkeypatch.setattr(ac.shutil, "which",
                        lambda name, *a, **k: None if name == "docker" else which(name, *a, **k))
    receipt = ac.run_check(_check("true", mode="docker"), "user-request", ws, [])
    assert receipt["status"] == "refused"
    assert receipt["code"] == ac.DOCKER_UNAVAILABLE
    assert ac.verification_from([receipt])["status"] == "unavailable"


def test_a_timed_out_docker_check_fails_and_removes_its_container(ws, tmp_path, monkeypatch):
    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    receipt = ac.run_check(_check("exec sleep 30", mode="docker"), "user-request", ws, [],
                           timeout=1)
    assert receipt["status"] == "failed" and receipt["reason"] == "timed out"
    (run,) = [argv for argv in fake_docker.calls(log) if argv[0] == "run"]
    name = run[run.index("--name") + 1]
    assert name.startswith("garuda-check-")
    assert ["rm", "--force", name] in fake_docker.calls(log)


def _label(argv, key):
    values = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--label"]
    return next(value.split("=", 1)[1] for value in values if value.split("=", 1)[0] == key)


@pytest.mark.skipif(sys.platform != "linux", reason="process identities are proved on Linux")
def test_a_docker_check_container_names_its_session_and_garuda_process(ws, tmp_path, monkeypatch):
    """A crash used to leave an unlabelled container nothing could tell was orphaned."""
    from garuda.runtime.recovery import _process_identity

    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    store, sid = _session(ws)
    ac.accept(store, sid, ws, [(_check("true", mode="docker"), "user-config")])
    (run,) = [argv for argv in fake_docker.calls(log) if argv[0] == "run"]
    assert "--rm" in run
    assert _label(run, "garuda.check") == sid
    assert _label(run, "garuda.check.pid") == str(os.getpid())
    assert _label(run, "garuda.check.identity") == _process_identity(os.getpid())
    assert _label(run, "garuda.check.host") == ac._host_tag() != ""


def _dead_process() -> dict:
    from garuda.runtime.recovery import _process_identity

    child = subprocess.Popen(["sleep", "30"])
    identity = _process_identity(child.pid)
    child.kill()
    child.wait()
    return {"pid": str(child.pid), "identity": identity}


def _labels(session, owner, host=None):
    return {"garuda.check": session, "garuda.check.pid": owner["pid"],
            "garuda.check.identity": owner["identity"],
            "garuda.check.host": host if host is not None else ac._host_tag()}


@pytest.mark.skipif(sys.platform != "linux", reason="process identities are proved on Linux")
def test_recover_removes_a_crashed_checks_container_and_never_a_live_ones(
        ws, tmp_path, monkeypatch):
    """A container of a Garuda killed mid-check kept running after `runtime recover`."""
    from garuda.runtime.recovery import _process_identity, recover

    bin_dir = tmp_path / "bin"
    log = fake_docker.install(bin_dir, monkeypatch)
    store, sid = _session(ws)
    dead = _dead_process()
    live = {"pid": str(os.getpid()), "identity": _process_identity(os.getpid())}
    fake_docker.add_container(bin_dir, "garuda-check-orphan", _labels(sid, dead))
    fake_docker.add_container(bin_dir, "garuda-check-running", _labels(sid, live))
    fake_docker.add_container(bin_dir, "garuda-check-elsewhere", _labels(sid, dead, "other-host"))
    fake_docker.add_container(bin_dir, "garuda-check-other", _labels("another-session", dead))
    fake_docker.add_container(bin_dir, "not-a-check", _labels(sid, dead))

    report = recover(store, sid, release_dead_owner=True)

    assert fake_docker.containers(bin_dir) == [
        "garuda-check-running", "garuda-check-elsewhere", "garuda-check-other", "not-a-check"]
    assert any("removed leftover check container garuda-check-orphan" in note
               for note in report.notes), report.notes
    assert any("kept check container garuda-check-running" in note for note in report.notes)
    assert ["container", "ls", "--all", "--quiet", "--no-trunc",
            "--filter", f"label=garuda.check={sid}"] in fake_docker.calls(log)
    # The whole-host sweep removes the other session's orphan too, still never a live one.
    ac.remove_orphaned_check_containers()
    assert fake_docker.containers(bin_dir) == [
        "garuda-check-running", "garuda-check-elsewhere", "not-a-check"]


def test_an_unanswering_docker_leaves_check_containers_with_a_note(ws, tmp_path, monkeypatch):
    fake_docker.install(tmp_path / "bin", monkeypatch)
    (tmp_path / "bin" / "docker").write_text("#!/bin/sh\necho 'Cannot connect' >&2\nexit 1\n")
    (note,) = ac.remove_orphaned_check_containers("s")
    assert "not inspected" in note and "Cannot connect" in note


@pytest.mark.parametrize("image, code", [
    ("missing:1", ac.DOCKER_IMAGE_MISSING), ("down:1", ac.DOCKER_UNAVAILABLE)])
def test_docker_checks_refusal_names_the_missing_docker_or_image(tmp_path, monkeypatch, image, code):
    fake_docker.install(tmp_path / "bin", monkeypatch)
    checks = [(_check("true"), "user-config"), (_check("true", mode="docker"), "user-config"),
              (_check("true", mode="docker", image=image), "trusted-project"),
              (_check("true", mode="docker", image="missing:never"), "agent-suggested")]
    images = ac.docker_check_images(checks)
    assert images == [ac.DEFAULT_CHECK_IMAGE, image]
    refused = ac.docker_checks_refusal(images)
    assert refused[0] == code and "nothing was started" in refused[1]
    assert ac.docker_checks_refusal([ac.DEFAULT_CHECK_IMAGE]) is None


def test_docker_check_config_keys():
    from garuda.config import garuda_yaml as gy

    parsed = gy.parse({"version": 1, "checks": [
        {"run": "pytest", "mode": "docker", "image": "my-checks:1"},
        {"run": "pytest", "mode": "docker"}]})
    assert parsed["checks"][0]["image"] == "my-checks:1"
    assert gy._check_key(parsed["checks"][0]) != gy._check_key(parsed["checks"][1])
    for bad in ({"run": "pytest", "image": "x"}, {"run": "pytest", "mode": "host", "image": "x"},
                {"run": "pytest", "mode": "docker", "image": "--privileged"}):
        with pytest.raises(gy.ConfigError):
            gy.parse({"version": 1, "checks": [bad]})


@pytest.mark.skipif(not fake_docker.real_image_available(),
                    reason=f"needs Docker and a local {fake_docker.LOCAL_IMAGE} image")
def test_real_docker_check_is_confined_and_judged_like_a_host_check(ws):
    image = fake_docker.LOCAL_IMAGE
    probe = ("test -f a.txt && test \"$(pwd)\" = /workspace && test \"$(id -u)\" != 0"
             " && ! touch a.txt 2>/dev/null && touch /tmp/x /scratch/y"
             " && ! wget -q -T 3 -O /dev/null http://1.1.1.1/ 2>/dev/null")
    passed = ac.run_check(_check(probe, mode="docker", image=image), "user-request", ws, [])
    assert passed["status"] == "passed", passed
    assert passed["image"] == image
    wrote = ac.run_check(_check("echo x > a.txt", mode="docker", image=image),
                         "user-request", ws, [])
    assert wrote["status"] == "failed", wrote
    assert "Read-only file system" in wrote["output_tail"]
    assert (ws / "a.txt").read_text() == "a\n"


@pytest.mark.skipif(sys.platform != "linux" or not fake_docker.real_image_available(),
                    reason=f"needs Linux, Docker and a local {fake_docker.LOCAL_IMAGE} image")
def test_real_docker_check_container_of_a_killed_garuda_is_removed_by_the_sweep(ws):
    """SIGKILL mid-check: the container keeps running until the sweep removes it."""
    import signal
    import time

    session = f"leak-{uuid.uuid4().hex}"
    docker = shutil.which("docker")

    def listed():
        return subprocess.run(
            [docker, "container", "ls", "--all", "--quiet", "--filter",
             f"label=garuda.check={session}"], capture_output=True, text=True,
            timeout=30).stdout.split()

    script = ("import sys; from garuda.core import acceptance as ac; "
              "ac.run_check({'run': 'sleep 300', 'mode': 'docker', 'image': sys.argv[2]}, "
              "'user-request', sys.argv[1], [], session_id=sys.argv[3])")
    child = subprocess.Popen([sys.executable, "-c", script, str(ws), fake_docker.LOCAL_IMAGE,
                              session], cwd=Path(__file__).resolve().parents[1],
                             start_new_session=True)
    try:
        deadline = time.time() + 60
        while not listed() and time.time() < deadline:
            time.sleep(0.5)
        assert listed(), "the check container never started"
        os.kill(child.pid, signal.SIGKILL)  # Garuda dies; its check container does not
        child.wait()
        time.sleep(1)
        assert listed(), "the container was expected to outlive the killed Garuda"
        notes = ac.remove_orphaned_check_containers(session)
        assert any("removed leftover check container garuda-check-" in note for note in notes), notes
        assert listed() == []
    finally:
        if child.poll() is None:
            child.kill()
        for identity in listed():
            subprocess.run([docker, "rm", "--force", identity], capture_output=True, timeout=60)


def test_output_is_bounded_and_redacted(ws):
    key = "sk-ant-" + "b" * 40
    store, sid = _session(ws)
    ac.accept(store, sid, ws, [(_check(f"echo {key}; yes x | head -5000"), "user-config")])
    (receipt,) = store.load_meta(sid)["acceptance_receipts"]
    assert key not in receipt["output_tail"] and len(receipt["output_tail"]) <= ac.OUTPUT_TAIL


@pytest.mark.parametrize("run, tool", [
    ("pytest -q", "pytest"), ("python -m pytest -x", "pytest"),
    ("/usr/bin/python3.12 -m pytest -q", "pytest"), ("uv run pytest", "pytest"),
    ("npm test", "npm"), (["cargo", "test"], "cargo"), ("CI=1 make test", "make"),
])
def test_infra_patterns_follow_the_tool(run, tool):
    assert ac.infra_patterns(run) == ac.INFRA[tool]


def test_a_check_flag_verifies_an_acp_session(tmp_path, monkeypatch, capsys):
    from tests.test_runtime_cli import _install_shim, _main, _on_path, _trusted_settings

    ws = _repo(tmp_path / "w")
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="success")
    _trusted_settings(tmp_path, monkeypatch)

    code, out = _main(monkeypatch, capsys, "run", "-t", "hi", "--workspace", str(ws),
                      "--runtime", "fakeacp", "--check", "test -f a.txt")

    assert code == 0, out
    assert "[garuda] verification: passed (user-request)" in out
    (meta,) = SessionStore().list_sessions()
    assert meta["state"]["verification"] == {"status": "passed", "authority": "user-request"}
    assert meta["status"] == "completed"


@pytest.mark.parametrize("wrapper", ["uv", "poetry", "pipenv", "hatch", "/opt/bin/uv"])
@pytest.mark.parametrize("argv", [False, True])
def test_composed_wrappers_invalidate_changed_pytest_infrastructure(wrapper, argv):
    command = [wrapper, "run", "/usr/bin/python3.12", "-m", "pytest", "-q"]
    receipt = ac.evaluate_receipt(
        {"run": command if argv else " ".join(command), "authority": "user-request"},
        before="candidate", after="candidate", exit_code=0, output="tests skipped",
        changed=["tests/conftest.py"], duration_s=1)
    assert receipt["status"] == "unverified"
    assert receipt["infra_changed"] == ["tests/conftest.py"]
    assert ac.verification_from([receipt])["status"] == "invalidated"


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv unavailable")
def test_real_uv_pytest_cannot_verify_a_candidate_that_disabled_its_tests(ws, monkeypatch):
    monkeypatch.setenv("UV_PYTHON", sys.executable)
    monkeypatch.setenv("UV_PYTHON_DOWNLOADS", "never")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    (ws / "test_example.py").write_text("def test_fails():\n    assert False\n")
    (ws / "conftest.py").write_text("")
    subprocess.run(["git", "add", "."], cwd=ws, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tests"],
                   cwd=ws, check=True)
    (ws / "conftest.py").write_text(
        "import pytest\ndef pytest_collection_modifyitems(items):\n"
        "    for item in items: item.add_marker(pytest.mark.skip(reason='disabled'))\n")
    receipt = ac.run_check({"run": [shutil.which("uv"), "run", sys.executable, "-m", "pytest",
                                     "-q", "-p", "no:cacheprovider"]},
                           "user-request", ws, ["conftest.py"])
    assert receipt["exit_code"] == 0
    assert "skipped" in receipt["output_tail"]
    assert receipt["status"] == "unverified"
    assert ac.verification_from([receipt])["status"] == "invalidated"
