"""Bounded descriptor reads for private cooperative ownership records.

These helpers check containment, file type, ownership, permissions and schema
version. Reading a record does not grant the authority it describes.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from garuda.runtime.strict_store import CorruptRecord, StorageUnavailable

LIMIT = 65_536
FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CorruptRecord("duplicate record field")
        result[key] = value
    return result


def _constant(value):
    raise CorruptRecord("nonfinite JSON number")


def private_file(fd: int) -> None:
    info = os.fstat(fd)
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise StorageUnavailable("record is not an owner-only regular file")


class UntrustedAncestor(StorageUnavailable):
    """A folder on a private path is writable by other users, or owned by one.

    ``folder`` is the first such folder; ``reason`` is ``"writable"`` (group- or
    world-writable, and not a root-owned sticky folder such as ``/tmp``) or
    ``"owner"`` (owned by a user other than root and the current user).
    """

    def __init__(self, folder: Path, reason: str):
        super().__init__(f"private directory has an untrusted ancestor: {folder}")
        self.folder = folder
        self.reason = reason


def open_directory(path: Path, *, private_ancestors: bool = True,
                   shared_ancestors: Path | None = None) -> int:
    """Traverse without links; by default also refuse writable ancestors.

    ``shared_ancestors``: a folder on ``path`` that, with every folder above it,
    may be writable by other users. Only Garuda's own package folder is passed
    (#1230): whoever can write to it or above it can rewrite Garuda's code there,
    so refusing its files protects nothing. Folders below it, and the owner rule
    everywhere, are checked as usual.
    """
    shared = len(shared_ancestors.parts) if shared_ancestors is not None else 0
    if shared and path.parts[:shared] != shared_ancestors.parts:
        shared = 0
    if not path.is_absolute() or ".." in path.parts:
        raise StorageUnavailable("private directory must have an absolute contained path")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, part in enumerate(path.parts[1:], start=1):
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | FLAGS, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            info = os.fstat(fd)
            shared_tmp = info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
            if info.st_uid not in (0, os.getuid()):
                raise UntrustedAncestor(Path(*path.parts[: index + 1]), "owner")
            if (private_ancestors and index >= shared and info.st_mode & 0o022
                    and not shared_tmp):
                raise UntrustedAncestor(Path(*path.parts[: index + 1]), "writable")
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_private_directory(path: Path) -> int:
    """Require a private leaf, retaining no-follow traversal of every ancestor."""
    fd = open_directory(path, private_ancestors=False)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise StorageUnavailable(f"{path} is not an owner-only directory")
        return fd
    except BaseException:
        os.close(fd)
        raise


def read_record(directory: int, name: str, *, versions=(1,), limit=LIMIT) -> dict | None:
    try:
        fd = os.open(name, os.O_RDONLY | FLAGS, dir_fd=directory)
    except FileNotFoundError:
        return None
    try:
        private_file(fd)
        with os.fdopen(os.dup(fd), "rb") as handle:
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise CorruptRecord("check record exceeds its bound")
        try:
            document = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
        except (ValueError, UnicodeError) as exc:
            raise CorruptRecord("unreadable check record") from exc
        if (not isinstance(document, dict) or type(document.get("version")) is not int
                or document["version"] not in versions):
            raise CorruptRecord("unsupported check record")
        return document
    finally:
        os.close(fd)
