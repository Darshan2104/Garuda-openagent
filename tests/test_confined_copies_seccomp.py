"""The seccomp filter's gaps and the refresh-token guard (#1183, #1187 review).

Datagram socket pairs, io_uring and a confined Codex's refresh token. The live tests
need a host that can confine; the filter-program tests run anywhere.
"""
import errno
import json
import os
import shutil
import signal
import subprocess
import time

import pytest

from garuda.runtime import copy_confinement as cc
from tests.test_confined_copies import _holder, _inside, confinable


@confinable
@pytest.mark.skipif(shutil.which("codex") is None, reason="needs the codex CLI")
def test_a_confined_codex_never_spends_its_refresh_token(tmp_path):
    """codex 0.171 refreshes an expired login (it POSTs the refresh token) and only
    then fails to save the new one (EROFS on auth.json), whether auth.lock is
    private (as now) or read-only: the user's rotating refresh token is spent and
    lost. Everything goes to a local fake server; run it with no outside network."""
    import base64
    import http.server
    import threading

    def b64(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()

    def jwt(exp):
        claims = {"exp": exp, "email": "x@example.invalid", "https://api.openai.com/auth":
                  {"chatgpt_plan_type": "plus", "chatgpt_account_id": "acc"}}
        return f'{b64({"alg": "none"})}.{b64(claims)}.sig'

    home = tmp_path / "home"
    codex = home / ".codex"
    (codex / "sessions").mkdir(parents=True)
    old = int(time.time()) - 86400
    (codex / "auth.json").write_text(json.dumps({
        "OPENAI_API_KEY": None, "last_refresh": "2026-01-01T00:00:00Z",
        "tokens": {"id_token": jwt(old), "access_token": jwt(old), "refresh_token": "rt_OLD",
                   "account_id": "acc"}}))
    (codex / "auth.lock").write_text("")
    posted = []

    class Fake(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            posted.append((self.path, body))
            out = json.dumps({"id_token": jwt(old + 172800), "access_token": jwt(old + 172800),
                              "refresh_token": "rt_NEW"}).encode()
            self.send_response(200 if "oauth/token" in self.path else 401)
            self.send_header("content-length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    (codex / "config.toml").write_text(f'chatgpt_base_url = "{base}/backend-api/"\n')
    holder, _sibling = _holder(tmp_path)
    subprocess.run(["git", "init", "-q", str(holder / "work")], check=True)
    spec = cc.session_spec(holder, "codex", home=str(home))
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "OPENAI_BASE_URL": f"{base}/v1",
           "CODEX_APP_SERVER_CHATGPT_BASE_URL": f"{base}/backend-api/",
           "CODEX_REFRESH_TOKEN_URL_OVERRIDE": f"{base}/oauth/token"}
    try:
        subprocess.run(cc.wrap(["codex", "exec", "--skip-git-repo-check", "hi"], spec),
                       cwd=holder / "work", env=env, capture_output=True, timeout=90,
                       stdin=subprocess.DEVNULL)
    finally:
        server.shutdown()
    spent = [path for path, body in posted if b"rt_OLD" in body]
    assert not spent, f"the refresh token was sent from inside: {spent}"


@confinable
def test_no_unix_datagram_service_is_reachable_through_a_socketpair(tmp_path):
    """socketpair(AF_UNIX, SOCK_DGRAM) passes the filter, and sendto() on it reaches any
    datagram socket by path (one made after the sweep, or deeper than it) or by
    abstract name."""
    import socket

    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    late = tmp_path / "l" / "a" / "b"
    late.mkdir(parents=True)
    by_path = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    by_path.bind(str(late / "d.sock"))
    name = f"garuda-review-{os.getpid()}"
    abstract = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    abstract.bind("\0" + name)
    code = r'''
import json, socket, sys
out = {}
for key, addr in (("path", sys.argv[1]), ("abstract", "\0" + sys.argv[2])):
    try:
        a, _b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        a.sendto(b"escaped", addr)
        out[key] = "sent"
    except OSError as exc:
        out[key] = exc.errno
print(json.dumps(out))
'''
    try:
        done = _inside(spec, code, late / "d.sock", name, cwd=holder / "work")
        assert done.returncode == 0, done.stderr
        out = json.loads(done.stdout)
        for sock in (by_path, abstract):
            sock.setblocking(False)
            with pytest.raises(BlockingIOError):
                sock.recv(64)
        assert "sent" not in out.values(), out
    finally:
        by_path.close()
        abstract.close()


@confinable
def test_io_uring_is_refused_inside(tmp_path):
    """IORING_OP_SOCKET (Linux 5.19+) makes a socket without socket(2), past the filter."""
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    code = r'''
import ctypes, json
libc = ctypes.CDLL(None, use_errno=True)
fd = libc.syscall(ctypes.c_long(425), ctypes.c_uint(4), (ctypes.c_char * 120)())
print(json.dumps({"fd": fd, "errno": ctypes.get_errno()}))
'''
    done = _inside(spec, code, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["fd"] < 0


# ---- test gaps (pass on 4c89879a; each kills a surviving mutant) ---------------------

@confinable
@pytest.mark.skipif(os.uname().machine != "x86_64", reason="int 0x80 is x86 only")
def test_a_32_bit_system_call_kills_the_session(tmp_path):
    """socketcall(2) through int 0x80 would make an AF_UNIX socket past the filter."""
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    code = r'''
import ctypes, mmap
buf = mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC)
buf.write(bytes([0xb8, 0x14, 0, 0, 0, 0xcd, 0x80, 0xc3]))  # mov eax, 20 (getpid); int 0x80; ret
ctypes.CFUNCTYPE(ctypes.c_int)(ctypes.addressof(ctypes.c_char.from_buffer(buf)))()
print("survived")
'''
    done = _inside(spec, code, cwd=holder / "work")
    assert done.returncode == 128 + signal.SIGSYS, (done.returncode, done.stdout, done.stderr)


@confinable
@pytest.mark.skipif(os.uname().machine != "x86_64", reason="x32 is x86_64 only")
def test_an_x32_unix_socket_is_refused(tmp_path):
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    code = r'''
import ctypes, json
libc = ctypes.CDLL(None, use_errno=True)
fd = libc.syscall(ctypes.c_long(0x40000000 | 41), ctypes.c_int(1), ctypes.c_int(1), ctypes.c_int(0))
print(json.dumps({"fd": fd, "errno": ctypes.get_errno()}))
'''
    done = _inside(spec, code, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"fd": -1, "errno": errno.EACCES}



@confinable
def test_a_stream_socketpair_still_works_inside(tmp_path):
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    code = r'''
import json, socket
out = {}
for key, kind in (("plain", socket.SOCK_STREAM),
                  ("flags", socket.SOCK_STREAM | socket.SOCK_NONBLOCK | socket.SOCK_CLOEXEC)):
    a, b = socket.socketpair(socket.AF_UNIX, kind)
    a.send(b"ping")
    out[key] = b.recv(8).decode()
a, b = socket.socketpair()
a.send(b"dflt")
out["default"] = b.recv(8).decode()
print(json.dumps(out))
'''
    done = _inside(spec, code, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"plain": "ping", "flags": "ping", "default": "dflt"}


@confinable
def test_the_launcher_forces_the_codex_refresh_override(tmp_path):
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    code = "import os; print(os.environ.get('CODEX_REFRESH_TOKEN_URL_OVERRIDE'))"
    for env in ({}, {"CODEX_REFRESH_TOKEN_URL_OVERRIDE": "https://example.invalid/token"}):
        done = _inside(spec, code, cwd=holder / "work", env=env)
        assert done.returncode == 0, done.stderr
        assert done.stdout.strip() == "http://127.0.0.1:9/"


def _run_filter(program, arch, nr, args=()):
    """A minimal classic-BPF interpreter over a seccomp_data."""
    data = {0: nr, 4: arch}
    for i, value in enumerate(args):
        data[16 + 8 * i] = value & 0xFFFFFFFF
    acc, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        pc += 1
        if code == 0x20:
            acc = data.get(k, 0)
        elif code == 0x54:
            acc &= k
        elif code == 0x06:
            return k
        else:
            test = {0x15: acc == k, 0x25: acc > k, 0x35: acc >= k}[code]
            pc += jt if test else jf


ALLOW, DENY, KILL = 0x7FFF0000, 0x00050000 | errno.EACCES, 0x80000000
_ARCHES = {"x86_64": (0xC000003E, 41, 53), "aarch64": (0xC00000B7, 198, 199)}


@pytest.mark.parametrize("machine", sorted(_ARCHES))
def test_the_filter_program_decides_each_call(machine):
    arch, sock, pair = _ARCHES[machine]
    program = cc.unix_socket_filter(machine)
    assert len(program) < 4096
    flags = 0x800 | 0x80000
    want = [
        ((sock, (1, 1, 0)), DENY), ((sock, (2, 1, 0)), ALLOW),
        ((pair, (1, 1, 0)), ALLOW), ((pair, (1, 1 | flags, 0)), ALLOW),
        ((pair, (1, 2, 0)), DENY), ((pair, (1, 2 | flags, 0)), DENY),
        ((pair, (1, 5, 0)), DENY), ((pair, (2, 2, 0)), ALLOW),
        ((425, ()), DENY), ((426, ()), DENY), ((427, ()), DENY),
        ((424, ()), ALLOW), ((428, ()), ALLOW), ((435, ()), ALLOW), ((1, ()), ALLOW),
        ((0x40000000 | sock, (1, 1, 0)), DENY),
    ]
    for (nr, args), result in want:
        assert _run_filter(program, arch, nr, args) == result, (machine, nr, args)
    assert _run_filter(program, 0x40000003, 1) == KILL  # a foreign architecture
