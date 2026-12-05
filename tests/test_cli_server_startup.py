"""`garuda serve` and `garuda web` start, refuse and stop without a traceback.

A new user's first `serve` or `web` on a busy port, a typo'd port number, or a
non-loopback host without a token used to end in a Python traceback; Ctrl-C on
`serve` did too, while `web` already printed one line. Each is now one `Error:`
line (exit 2) or one "stopped" line (exit 0).
"""

import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from garuda.interfaces import main as cli
from garuda.interfaces.web.http import BIND_HOST, bind
from garuda.interfaces.web.routes import DashboardContext


def _busy_socket() -> socket.socket:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock


@pytest.mark.parametrize("command", ["serve", "web"])
@pytest.mark.parametrize("port", ["70000", "-1", "http"])
def test_an_invalid_port_is_a_usage_error(command, port, capsys):
    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args([command, "--port", port])
    assert stop.value.code == 2
    assert "must be a port number from 0 to 65535" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["serve", "web"])
def test_a_valid_port_still_parses(command):
    assert cli.build_parser().parse_args([command, "--port", "0"]).port == 0
    assert cli.build_parser().parse_args([command, "--port", "65535"]).port == 65535


def test_serve_on_a_public_host_without_a_token_is_one_error_line(monkeypatch, capsys):
    monkeypatch.delenv("GARUDA_SERVE_TOKEN", raising=False)
    args = cli.build_parser().parse_args(["serve", "--host", "0.0.0.0", "--port", "0"])
    assert cli._run_serve_until_interrupted(args) == 2
    err = capsys.readouterr().err
    assert err.startswith("Error: Refusing to serve on non-loopback host")
    assert "Traceback" not in err


def test_serve_on_a_busy_port_is_one_error_line(capsys):
    held = _busy_socket()
    try:
        port = held.getsockname()[1]
        args = cli.build_parser().parse_args(["serve", "--port", str(port), "--token", "t"])
        assert cli._run_serve_until_interrupted(args) == 2
    finally:
        held.close()
    err = capsys.readouterr().err
    assert err.startswith("Error: ") and "Traceback" not in err


def test_web_with_no_free_port_is_one_error_line(monkeypatch, capsys):
    async def no_port(args):
        raise OSError("No free port in 8787-8796; pass --port to choose another.")

    monkeypatch.setattr(cli, "run_web", no_port)
    args = cli.build_parser().parse_args(["web", "--no-browser"])
    assert cli._run_web_until_interrupted(args) == 2
    assert capsys.readouterr().err == ("Error: No free port in 8787-8796; pass --port to choose another.\n")


def test_the_port_walk_stops_at_the_last_valid_port(tmp_path):
    """Walking up from near 65535 must not reach 65536, which raises OverflowError."""
    held = socket.socket()
    try:
        held.bind((BIND_HOST, 65535))
        held.listen(1)
    except OSError:
        held.close()
        pytest.skip("port 65535 is not available to occupy on this machine")
    ctx = DashboardContext(port=65535, token="t", store=None)
    try:
        with pytest.raises(OSError, match="No free port in 65535-65535"):
            bind(ctx, 65535)
    finally:
        held.close()


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT delivery differs on Windows")
def test_ctrl_c_stops_garuda_serve_with_one_line_and_no_traceback(tmp_path):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "garuda.interfaces.main",
            "serve",
            "--port",
            "0",
            "--token",
            "t",
            "--workspace",
            str(tmp_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        deadline = time.monotonic() + 60
        line = ""
        while time.monotonic() < deadline:
            line = process.stdout.readline()
            if "listening" in line or not line:
                break
        assert "listening" in line, process.stderr.read()
        process.send_signal(signal.SIGINT)
        _out, err = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
    assert process.returncode == 0, err
    assert "Traceback" not in err and "KeyboardInterrupt" not in err
    assert err.strip() == "Garuda JSON-RPC server stopped."
