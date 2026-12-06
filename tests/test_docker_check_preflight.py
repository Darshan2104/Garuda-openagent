"""A run or flow with a `mode: docker` check refuses at start when Docker or the image is missing.

Before, a flow learned it only at the check phase, after every step had run
(and spent model quota); a `garuda run` only after its agent finished. The
check-time refusal stays: Docker can go away during a flow.
"""

from __future__ import annotations

import sys

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from tests import fake_docker
from tests.test_checked_flow_prestart import _run, _shim, _stopped, harness  # noqa: F401

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")

FLOW = (
    "version: 1\nroles:\n  gone: {harness: fakeout}\n"
    "flows:\n  one:\n    steps:\n    - {id: only, role: gone}\n"
)


def _docker_check(image):
    return f"checks:\n  - {{run: 'true', mode: docker, image: '{image}'}}\n"


def _write(text):
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(text)


@pytest.mark.parametrize(
    "image, code",
    [("missing:1", "verification.docker_image_missing"), ("down:1", "verification.docker_unavailable")],
)
@pytest.mark.parametrize("cli_check", [False, True])
def test_flow_run_refuses_before_any_step_without_docker_or_its_image(
    harness,  # noqa: F811
    monkeypatch,
    capsys,
    image,
    code,
    cli_check,
):
    workspace, bin_dir = harness
    log = fake_docker.install(bin_dir, monkeypatch)
    _write(FLOW + _docker_check(image))
    _shim(bin_dir / "out-shim", "success")

    rc, out = _run(
        monkeypatch,
        capsys,
        "run",
        "one",
        "-t",
        "say hi",
        "--workspace",
        str(workspace),
        *(["--check", "true"] if cli_check else []),
    )

    assert rc == 2 and f"{code}: a `mode: docker` check cannot run" in out, out
    assert image in out or "Docker" in out
    assert SessionStore().list_sessions(limit=None) == []  # no flow, no step session
    assert not [argv for argv in fake_docker.calls(log) if argv[0] == "run"]


def test_flow_resume_refuses_before_any_step_when_docker_went_away(harness, monkeypatch, capsys):  # noqa: F811
    workspace, bin_dir = harness
    fake_docker.install(bin_dir, monkeypatch)
    _write(FLOW + _docker_check(fake_docker.LOCAL_IMAGE))
    rc, out = _run(
        monkeypatch, capsys, "run", "one", "-t", "say hi", "--workspace", str(workspace), "--check", "true"
    )
    assert rc == 3, out
    flow_id = _stopped(out)["flow_session"]
    _shim(bin_dir / "out-shim", "success")
    (bin_dir / "docker").write_text("#!/bin/sh\necho 'Cannot connect to the Docker daemon' >&2\nexit 1\n")

    rc, out = _run(monkeypatch, capsys, "resume", flow_id)

    assert rc == 2 and "verification.docker_unavailable" in out, out
    store = SessionStore()
    assert [r["attempt"] for r in engine.receipts(store, flow_id)] == [1]
    assert store.load_meta(flow_id)["flow_state"] == "stopped"


@pytest.mark.parametrize(
    "image, code",
    [("missing:1", "verification.docker_image_missing"), ("down:1", "verification.docker_unavailable")],
)
def test_garuda_run_refuses_before_its_agent_without_docker_or_its_image(
    tmp_path, monkeypatch, capsys, image, code
):
    from tests.test_runtime_cli import (
        _git_workspace,
        _install_shim,
        _main,
        _on_path,
        _trusted_settings,
    )

    ws = _git_workspace(tmp_path)
    marker = tmp_path / "launched.txt"
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", marker=marker)
    _trusted_settings(tmp_path, monkeypatch)
    log = fake_docker.install(tmp_path / "docker-bin", monkeypatch)
    _write("version: 1\n" + _docker_check(image))

    rc, out = _main(
        monkeypatch, capsys, "run", "-t", "must not run", "--workspace", str(ws), "--runtime", "fakeacp"
    )

    assert rc == 2 and f"{code}: a `mode: docker` check cannot run" in out, out
    assert not marker.exists()
    assert SessionStore().list_sessions() == []
    assert not [argv for argv in fake_docker.calls(log) if argv[0] == "run"]
