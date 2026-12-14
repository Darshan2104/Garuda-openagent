"""Gap tests for the confinement checks no test covered (#1187, #1183): each kills a
mutant that left every other test passing. The first two are the reviewer's."""
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import pytest

from garuda.runtime import copy_confinement as cc
from garuda.runtime.owned_role import _confined_copy
from tests.test_confined_copies import _holder, _inside, confinable


@confinable
def test_killing_the_launcher_ends_everything_inside(tmp_path):
    """The owned worker's cleanup kills the launcher it started; nothing in the
    namespace may outlive it and keep writing the copy after its closure."""
    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    marker = holder / "work" / "alive"
    code = "import sys, time\nwhile True:\n    open(sys.argv[1], 'a').write('x')\n    time.sleep(0.05)\n"
    proc = subprocess.Popen(cc.wrap([sys.executable, "-c", code, str(marker)], spec),
                            cwd=holder / "work")
    deadline = time.monotonic() + 30
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    proc.kill()
    proc.wait()
    time.sleep(1)
    size = marker.stat().st_size
    time.sleep(1)
    assert marker.stat().st_size == size


def test_a_mount_that_cannot_be_made_read_only_fails_the_launch(monkeypatch, tmp_path):
    """Only a mount this user cannot reach may stay writable; any other remount
    failure must stop the launch (exit 126), never leave the mount writable."""
    monkeypatch.setattr(cc, "_mounts", lambda: [(str(tmp_path), ["rw"])])

    def refuse(libc, target, options):
        raise OSError(errno.EPERM, "remount refused")

    monkeypatch.setattr(cc, "_read_only", refuse)
    with pytest.raises(OSError):
        cc._all_read_only(None)


MASKS = r'''
import json, os, stat, sys
null = os.stat("/dev/null")
out = {}
for path in sys.argv[1:]:
    info = os.stat(path)
    entry = {"null": stat.S_ISCHR(info.st_mode) and info.st_rdev == null.st_rdev,
             "sock": stat.S_ISSOCK(info.st_mode)}
    if not stat.S_ISDIR(info.st_mode):
        try:
            entry["read"] = open(path).read()
        except OSError as exc:
            entry["read"] = exc.errno
        try:
            open(path, "a").write("x")
            entry["write"] = "done"
        except OSError as exc:
            entry["write"] = exc.errno
    else:
        try:
            os.mkdir(os.path.join(path, "made"))
            entry["write"] = "done"
        except OSError as exc:
            entry["write"] = exc.errno
    out[path] = entry
print(json.dumps(out))
'''


def _masked(tmp_path):
    holder, _sibling = _holder(tmp_path)
    secrets = tmp_path / "secrets"
    (secrets / "dir").mkdir(parents=True)
    secret = secrets / "secret"
    secret.write_text("secret")
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    spec["hide"] = sorted({*spec["hide"], os.path.realpath(secret), os.path.realpath(secrets / "dir")})
    assert cc.valid_spec(spec, str(holder))
    return holder, spec, os.path.realpath(secret), os.path.realpath(secrets / "dir")


@confinable
def test_a_hidden_file_reads_as_dev_null_inside(tmp_path):
    holder, spec, secret, _dir = _masked(tmp_path)
    done = _inside(spec, MASKS, secret, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    entry = json.loads(done.stdout)[secret]
    assert entry["null"] and entry["read"] == ""


@confinable
def test_writing_a_masked_path_fails(tmp_path):
    holder, spec, secret, directory = _masked(tmp_path)
    done = _inside(spec, MASKS, secret, directory, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    # A write to the /dev/null bind goes to the device, not the hidden file.
    assert out[directory]["write"] == errno.EROFS, out
    assert (tmp_path / "secrets" / "secret").read_text() == "secret"


def test_confined_copy_refuses_an_invalid_spec(tmp_path, monkeypatch):
    # The refusal is a check of the spec alone, made wherever a worker runs: test it
    # on any host, with only the spec builder's host check passed.
    monkeypatch.setattr(cc, "unavailable_reason", lambda: None)
    flow = tmp_path / "flow"
    holder = flow / "copies" / ("a" * 32)
    (holder / "work").mkdir(parents=True)
    other = flow / "copies" / ("b" * 32)
    flow, holder = flow.resolve(), holder.resolve()
    good = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    assert cc.valid_spec(good, str(holder))
    assert _confined_copy(flow, holder / "work", good) == holder / "work"
    bad_specs = [
        {**good, "write": [*good["write"], str(tmp_path)]},
        {**good, "version": good["version"] + 1},
        {**good, "extra": 1},
        {**good, "hide": []},
        {**good, "holder": str(other)},
        None,
    ]
    for bad in bad_specs:
        assert not cc.valid_spec(bad, str(holder)), bad
        assert _confined_copy(flow, holder / "work", bad) is None, bad


@confinable
def test_a_socket_in_home_is_hidden_inside(tmp_path):
    holder, _sibling = _holder(tmp_path)
    # Outside /run, /tmp and /var/tmp, so only the sweep of HOME can find it.
    home = tempfile.mkdtemp(dir="/dev/shm", prefix="garuda-gap-")
    server = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    try:
        os.makedirs(os.path.join(home, "s"))
        os.chdir(os.path.join(home, "s"))  # a relative name stays under the path limit
        server.bind("home.sock")
        os.chdir(here)
        sock = os.path.realpath(os.path.join(home, "s", "home.sock"))
        spec = cc.session_spec(holder, None, home=home)
        assert sock in spec["hide"]
        done = _inside(spec, MASKS, sock, cwd=holder / "work", env={"HOME": home})
        assert done.returncode == 0, done.stderr
        entry = json.loads(done.stdout)[sock]
        assert entry["null"] and not entry["sock"], entry
    finally:
        os.chdir(here)
        server.close()
        shutil.rmtree(home, ignore_errors=True)
