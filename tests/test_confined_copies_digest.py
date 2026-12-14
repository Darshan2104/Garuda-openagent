"""The freeze's digest honours the capture's snapshot limits (#1183 review)."""
import hashlib
import json
import os
import stat
import time
from types import SimpleNamespace

import pytest

from garuda.flows.delegate_edit import _EditDelegate
from garuda.runtime import copy_confinement as cc
from garuda.workspace import snapshot_proto as snap


def _reference_digest(path):
    """The digest algorithm as it was before the limits (must stay byte-identical)."""
    root = os.fspath(path)
    digest = hashlib.sha256()
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        dirs.sort()
        relative = os.path.relpath(current, root)
        digest.update(json.dumps(["d", relative, stat.S_IMODE(os.lstat(current).st_mode)])
                      .encode("utf-8", "surrogateescape") + b"\n")
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(current, d))]):
            entry = os.path.join(current, name)
            info = os.lstat(entry)
            name_in = os.path.join(relative, name)
            if stat.S_ISLNK(info.st_mode):
                record = ["l", name_in, os.readlink(entry)]
            elif stat.S_ISREG(info.st_mode):
                content = hashlib.sha256()
                with open(entry, "rb", buffering=0) as handle:
                    for block in iter(lambda: handle.read(1 << 20), b""):
                        content.update(block)
                record = ["f", name_in, stat.S_IMODE(info.st_mode), content.hexdigest()]
            else:
                record = ["o", name_in, stat.S_IFMT(info.st_mode)]
            digest.update(json.dumps(record).encode("utf-8", "surrogateescape") + b"\n")
    return "sha256:" + digest.hexdigest()


def _sparse(path, size):
    with open(path, "wb") as handle:
        handle.truncate(size)


def test_a_copy_digest_never_reads_past_the_capture_limits(tmp_path):
    """A session can make a sparse file of terabytes in its own copy at no disk cost;
    the freeze's digest reads every byte (about 4.5 s per GiB on dev1) before the
    capture's 100 MiB limit is ever checked."""
    work = tmp_path / "work"
    work.mkdir()
    with open(work / "big", "wb") as handle:
        handle.truncate(4 << 30)  # 4 GiB, sparse; ext4 allows 16 TiB
    started = time.monotonic()
    try:
        cc.copy_digest(work)
    except OSError:
        pass  # a refusal is fine: the freeze leaves it unfrozen, so it is never captured
    assert time.monotonic() - started < 3


def test_a_file_over_the_size_limit_refuses_at_once(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    try:
        _sparse(work / "big", 1 << 44)  # 16 TiB
    except OSError:
        _sparse(work / "big", snap.DEFAULT_LIMITS.max_file_bytes + 1)
    started = time.monotonic()
    with pytest.raises(OSError):
        cc.copy_digest(work)
    assert time.monotonic() - started < 1


def test_a_file_at_the_size_limit_is_still_digested(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "f").write_bytes(b"x" * 10)
    limits = snap.Limits(max_file_bytes=10)
    assert cc.copy_digest(work, limits=limits) == _reference_digest(work)
    (work / "g").write_bytes(b"x" * 11)
    with pytest.raises(OSError):
        cc.copy_digest(work, limits=limits)


def test_too_many_files_refuses(tmp_path):
    work = tmp_path / "work"
    (work / "sub").mkdir(parents=True)
    for index in range(3):
        (work / "sub" / f"f{index}").write_text("x")
    limits = snap.Limits(max_files=3)
    assert cc.copy_digest(work, limits=limits) == _reference_digest(work)
    (work / "sub" / "f3").write_text("x")
    with pytest.raises(OSError):
        cc.copy_digest(work, limits=limits)


def test_too_many_total_bytes_refuses(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    for name in ("a", "b"):
        (work / name).write_bytes(b"x" * 6)
    with pytest.raises(OSError):
        cc.copy_digest(work, limits=snap.Limits(max_total_bytes=11))
    assert cc.copy_digest(work, limits=snap.Limits(max_total_bytes=12)) == _reference_digest(work)


def test_a_normal_copy_digests_exactly_as_before(tmp_path):
    work = tmp_path / "work"
    (work / "a" / "b").mkdir(parents=True)
    (work / "a" / "b" / "f.txt").write_text("hello\n")
    (work / "run.sh").write_text("#!/bin/sh\n")
    os.chmod(work / "run.sh", 0o755)
    (work / "empty").write_bytes(b"")
    (work / "big").write_bytes(os.urandom(3 << 20))
    os.symlink("a/b/f.txt", work / "link")
    os.symlink("a", work / "dirlink")
    os.symlink("nowhere", work / "dangling")
    try:
        (work / os.fsdecode(b"bad-\xff-name")).write_text("x")
    except OSError:
        pass
    assert cc.copy_digest(work) == _reference_digest(work)
    assert cc.copy_digest(work, limits=snap.Limits()) == _reference_digest(work)


def test_an_oversized_copy_stays_unfrozen_in_the_freeze(tmp_path):
    holder = tmp_path / "holder"
    (holder / "work").mkdir(parents=True)
    _sparse(holder / "work" / "big", snap.DEFAULT_LIMITS.max_file_bytes + 1)
    me = SimpleNamespace(frozen_labels={})
    try:
        _EditDelegate._freeze(me, "w1", holder)
    finally:
        cc.thaw(holder / "work")
    assert me.frozen_labels == {}


def test_a_normal_copy_is_frozen_in_the_freeze(tmp_path):
    holder = tmp_path / "holder"
    (holder / "work").mkdir(parents=True)
    (holder / "work" / "f").write_text("x")
    me = SimpleNamespace(frozen_labels={})
    try:
        _EditDelegate._freeze(me, "w1", holder)
        assert me.frozen_labels["w1"].startswith("sha256:")
    finally:
        cc.thaw(holder / "work")
