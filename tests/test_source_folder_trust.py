"""#1230: admitted configuration sources below folders other users can write to.

A checked flow verifies its admitted sources in an owned worker, which refused
every source below a group- or world-writable folder. Garuda's packaged harness
catalogs (``garuda/acp/builtin/*.json``) are such sources, so every checked flow
failed when Garuda was installed under a shared-writable folder (a GitHub
runner's ``/opt/hostedtoolcache``), with a bare
``flow.verification_reconciliation_required`` and the flow left ``interrupted``.

Now the package folder and the folders above it may be shared-writable (whoever
can write there can rewrite Garuda's code anyway); folders inside the package,
the owner rule and the digest check still apply. A configuration source of the
user's own below such a folder is still refused, with its own stop code, a
message naming the folder and the remedy, and a recorded stop.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from garuda import config_sources
from garuda.config_sources import (
    PACKAGE,
    UNTRUSTED_SOURCE_STOP,
    packaged_root,
    untrusted_source_folder,
    untrusted_source_message,
    verify_sources,
)
from garuda.runtime.private_records import UntrustedAncestor, open_directory

REPO = PACKAGE.parent
STOP = UNTRUSTED_SOURCE_STOP

posix = pytest.mark.skipif(os.name != "posix", reason="POSIX folder modes")
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _source(path: Path, digest: str | None = None) -> dict:
    return {"path": str(path), "digest": digest if digest is not None else _digest(path)}


def _refused_folder(path: Path):
    """The strict rule's refusal for ``path``'s folder, or None."""
    try:
        os.close(open_directory(path.parent))
    except UntrustedAncestor as exc:
        return exc
    return None


@pytest.fixture
def private_tmp(tmp_path):
    if _refused_folder(tmp_path / "x") is not None:
        pytest.skip("this host's temporary folder is itself shared-writable")
    return tmp_path


@pytest.fixture(scope="module")
def shared_install(tmp_path_factory):
    """A copy of the garuda package installed below a world-writable folder (chmod 777)."""
    root = tmp_path_factory.mktemp("install")
    shared = root / "shared"
    site = shared / "lib" / "site-packages"
    site.mkdir(parents=True)
    shutil.copytree(PACKAGE, site / "garuda",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules"))
    shared.chmod(0o777)
    yield site
    shared.chmod(0o755)


def _verify_from(site: Path, sources: list[dict]) -> str:
    """``verify_sources`` from the installed copy, run as the owned worker runs (``-I``)."""
    code = ("import json,sys;sys.path.insert(0,sys.argv[1]);"
            "from garuda.config_sources import verify_sources\n"
            "try:\n verify_sources(json.loads(sys.argv[2]));print('ok')\n"
            "except Exception as exc:\n print(type(exc).__name__)")
    done = subprocess.run([sys.executable, "-I", "-c", code, str(site), json.dumps(sources)],
                          capture_output=True, text=True, timeout=60, check=True)
    return done.stdout.strip()


# -- the source rule ---------------------------------------------------------------


@posix
def test_a_packaged_catalog_below_a_world_writable_install_is_verified(shared_install):
    catalog = shared_install / "garuda" / "acp" / "builtin" / "claude.json"
    assert _refused_folder(catalog) is not None  # the install really is shared-writable
    assert _verify_from(shared_install, [_source(catalog)]) == "ok"


@posix
def test_a_changed_packaged_file_is_still_caught_by_its_digest(shared_install):
    catalog = shared_install / "garuda" / "acp" / "builtin" / "codex.json"
    stale = hashlib.sha256(b"what the parent parsed").hexdigest()
    assert _verify_from(shared_install, [_source(catalog, stale)]) == "SourceChanged"


@posix
def test_a_shared_writable_folder_inside_the_package_is_still_refused(shared_install):
    """Only the package folder and the folders above it are exempt."""
    builtin = shared_install / "garuda" / "acp" / "builtin"
    builtin.chmod(0o777)
    try:
        assert _verify_from(shared_install, [_source(builtin / "claude.json")]) \
            == "UntrustedAncestor"
    finally:
        builtin.chmod(0o755)


@posix
def test_a_world_writable_package_folder_itself_is_exempt(shared_install):
    package = shared_install / "garuda"
    package.chmod(0o777)
    try:
        catalog = package / "acp" / "builtin" / "claude.json"
        assert _verify_from(shared_install, [_source(catalog)]) == "ok"
    finally:
        package.chmod(0o755)


@posix
def test_a_user_source_in_a_group_writable_folder_is_refused_naming_it(private_tmp):
    agent = private_tmp / "home" / ".agent"
    agent.mkdir(parents=True)
    settings = agent / "garuda.yaml"
    settings.write_text("version: 1\n")
    agent.chmod(0o775)  # made under `umask 002`
    try:
        with pytest.raises(UntrustedAncestor) as refused:
            verify_sources([_source(settings)])
        assert refused.value.folder == agent and refused.value.reason == "writable"
        found = untrusted_source_folder([_source(settings)])
        assert found is not None and found.folder == agent
        message = untrusted_source_message(found)
        assert str(agent) in message and f"chmod go-w {agent}" in message
    finally:
        agent.chmod(0o755)
    assert verify_sources([_source(settings)]) == {"valid": True}
    assert untrusted_source_folder([_source(settings)]) is None


def test_the_message_without_a_found_folder_still_says_what_to_do():
    assert "chmod go-w" in untrusted_source_message(None)


@posix
def test_a_link_to_the_package_from_a_writable_folder_gets_no_exemption(private_tmp):
    shared = private_tmp / "shared"
    shared.mkdir()
    (shared / "garuda").symlink_to(PACKAGE, target_is_directory=True)
    lookalike = shared / "site" / "garuda" / "acp" / "builtin"
    lookalike.mkdir(parents=True)
    shutil.copy(PACKAGE / "acp" / "builtin" / "claude.json", lookalike / "claude.json")
    shared.chmod(0o777)
    try:
        linked = shared / "garuda" / "acp" / "builtin" / "claude.json"
        assert packaged_root(linked) is None
        with pytest.raises(UntrustedAncestor):
            verify_sources([_source(linked)])
        # Nor does a folder that merely looks like the package.
        assert packaged_root(lookalike / "claude.json") is None
        with pytest.raises(UntrustedAncestor):
            verify_sources([_source(lookalike / "claude.json")])
    finally:
        shared.chmod(0o755)


def test_only_a_contained_path_inside_the_real_package_counts_as_packaged():
    catalog = PACKAGE / "acp" / "builtin" / "claude.json"
    assert packaged_root(catalog) == PACKAGE
    assert PACKAGE == Path(os.path.realpath(config_sources.__file__)).parent
    for path in (PACKAGE, PACKAGE.parent / "garuda.yaml", Path("garuda/acp/builtin/claude.json"),
                 PACKAGE / "acp" / ".." / ".." / "x.json",
                 Path(str(PACKAGE) + "-evil") / "acp" / "x.json"):
        assert packaged_root(path) is None, path


# -- whole checked flows (the owned worker is Linux-only) ---------------------------


def _shim(path: Path) -> None:
    path.write_text(f"#!/bin/sh\nPYTHONPATH={REPO} exec {sys.executable} -m garuda.acp.fake_agent "
                    "--profile success --agent-info '{\"version\": \"1\"}' \"$@\"\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    from garuda.config import garuda_yaml as gy
    from tests.test_roles import _repo

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _shim(bin_dir / "ok-shim")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    settings = Path(os.environ["GARUDA_GLOBAL_SETTINGS"])
    settings.write_text(
        "runtimes:\n"
        "  - {runtime_id: fakeok, kind: acp, command: [ok-shim], version: '1', setup: shim,\n"
        "     modes: {ask: readonly, edit: smart, judge: auto, everything: yolo}}\n")
    gy.user_path().write_text("version: 1\nroles:\n  doer: {harness: fakeok}\n"
                              "flows:\n  one:\n    steps:\n    - {id: only, role: doer}\n")
    return _repo(tmp_path / "ws")


def _flow_meta():
    from garuda.core.sessions import SessionStore

    store = SessionStore()
    flows = [meta for meta in store.list_sessions(None) if "flow_state" in meta]
    assert len(flows) == 1, flows
    return store, flows[0]


def _run(monkeypatch, capsys, *argv):
    from tests.test_runtime_cli import _main

    return _main(monkeypatch, capsys, "flow", *argv)


@linux
def test_issue_repro_a_checked_flow_runs_from_a_world_writable_install(shared_install, harness):
    """`pip install` into a venv below a chmod 777 folder, then `flow run --check` (#1230)."""
    code = ("import sys;sys.path.insert(0,sys.argv[1]);sys.argv=['garuda',*sys.argv[2:]];"
            "from garuda.interfaces.main import main;main()")
    done = subprocess.run(
        [sys.executable, "-I", "-c", code, str(shared_install),
         "flow", "run", "one", "-t", "say hi", "--workspace", str(harness), "--check", "true"],
        capture_output=True, text=True, timeout=300, cwd=harness)
    out = done.stdout + done.stderr
    assert "protected flow evidence is unavailable" not in out, out
    assert done.returncode == 0, out
    _store, meta = _flow_meta()
    assert meta["flow_state"] == "completed", meta
    assert meta["state"]["verification"]["status"] == "passed", meta


def _assert_recorded_stop(monkeypatch, capsys, agent, out):
    from garuda.flows import engine

    assert STOP in out and str(agent) in out and f"chmod go-w {agent}" in out, out
    assert "protected flow evidence is unavailable" not in out, out
    store, meta = _flow_meta()
    assert meta["flow_state"] == "stopped", meta
    assert meta["flow_stop"]["code"] == STOP, meta["flow_stop"]
    assert str(agent) in meta["flow_stop"]["message"], meta["flow_stop"]
    rc, shown = _run(monkeypatch, capsys, "show", meta["session_id"])
    assert STOP in shown and str(agent) in shown, shown
    return engine.receipts(store, meta["session_id"])


@linux
def test_a_group_writable_agent_folder_stops_the_flow_with_a_recorded_stop(
        harness, monkeypatch, capsys):
    from garuda.config import garuda_yaml as gy

    agent = gy.user_path().parent
    agent.chmod(0o775)  # a ~/.agent made under `umask 002`
    try:
        rc, out = _run(monkeypatch, capsys, "run", "one", "-t", "say hi",
                       "--workspace", str(harness), "--check", "true")
    finally:
        agent.chmod(0o700)
    assert rc != 0, out
    assert _assert_recorded_stop(monkeypatch, capsys, agent, out) == []  # no step ran
    _resumes(monkeypatch, capsys)


def _resumes(monkeypatch, capsys):
    """Fixed (`chmod go-w`): the same checked flow resumes and passes its check."""
    rc, out = _run(monkeypatch, capsys, "resume", _flow_meta()[1]["session_id"])
    assert rc == 0, out
    _store, meta = _flow_meta()
    assert meta["flow_state"] == "completed", meta
    assert meta["state"]["verification"]["status"] == "passed", meta


def _chmod_on_source_check(monkeypatch, folder: Path, nth: int) -> list:
    """Make ``folder`` group-writable just before the ``nth`` owned source check."""
    from garuda.core import acceptance_work

    owned_call = acceptance_work.owned_call
    calls = []

    async def observed(operation, *args, **kwargs):
        if operation == "admitted-sources":
            calls.append(operation)
            if len(calls) == nth:
                folder.chmod(0o775)
        return await owned_call(operation, *args, **kwargs)

    monkeypatch.setattr(acceptance_work, "owned_call", observed)
    return calls


@linux
def test_a_folder_made_group_writable_before_the_step_settles_the_attempt_stopped(
        harness, monkeypatch, capsys):
    """The owned step's own source check (before its worker starts) refuses with the
    code and a stopped receipt, not a bare worker error and an `interrupted` flow."""
    from garuda.config import garuda_yaml as gy

    agent = gy.user_path().parent
    calls = _chmod_on_source_check(monkeypatch, agent, 2)
    try:
        rc, out = _run(monkeypatch, capsys, "run", "one", "-t", "say hi",
                       "--workspace", str(harness), "--check", "true")
    finally:
        agent.chmod(0o700)
    assert len(calls) >= 2, (calls, out)
    assert rc != 0, out
    receipts = _assert_recorded_stop(monkeypatch, capsys, agent, out)
    assert [(r["step"], r["status"], r["stop"]["code"]) for r in receipts] == [
        ("only", "stopped", STOP)], receipts
    assert str(agent) in receipts[0]["stop"]["message"]
    _resumes(monkeypatch, capsys)


@linux
def test_a_folder_made_group_writable_while_the_step_ran_names_the_folder(
        harness, monkeypatch, capsys):
    """After the worker closed, the source recheck still says `flow.authority_changed`
    (the authority the attempt was admitted with changed mid-flow), and its message
    now names the folder and the remedy."""
    from garuda.config import garuda_yaml as gy
    from garuda.flows import engine

    agent = gy.user_path().parent
    calls = _chmod_on_source_check(monkeypatch, agent, 3)
    try:
        rc, out = _run(monkeypatch, capsys, "run", "one", "-t", "say hi",
                       "--workspace", str(harness), "--check", "true")
    finally:
        agent.chmod(0o700)
    assert len(calls) >= 3, (calls, out)
    assert rc != 0, out
    assert "flow.authority_changed" in out and f"chmod go-w {agent}" in out, out
    store, meta = _flow_meta()
    assert meta["flow_state"] == "stopped", meta
    assert meta["flow_stop"]["code"] == "flow.authority_changed", meta["flow_stop"]
    receipts = engine.receipts(store, meta["session_id"])
    assert [(r["step"], r["status"], r["stop"]["code"]) for r in receipts] == [
        ("only", "stopped", "flow.authority_changed")], receipts
    assert str(agent) in receipts[0]["stop"]["message"]
