"""Strict local storage for ownership records (plan task B.0, issue #157).

Every record Garuda uses to decide who may mutate something — workspace leases,
capacity reservations, queue state — goes through these helpers:

- the directory is owner-only (``0700``) and may not be a symlink;
- an exclusive ``fcntl.flock`` on ``<dir>/.lock`` (opened without following a
  symlink) serializes read-check-write cycles across processes; if it cannot
  be taken the caller gets :class:`StorageUnavailable` and nothing is written;
- documents are read without following symlinks; unreadable, malformed or
  future-version documents raise :class:`CorruptRecord` and are left in place
  for diagnosis;
- writes go to a temporary file, are fsynced, renamed over the old document,
  and the directory is fsynced, so a crash leaves either the old or the new
  version, never a partial one. Files are ``0600``.

POSIX only: without ``fcntl`` every mutation refuses.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import stat
import uuid
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None  # type: ignore[assignment]

_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


class StorageError(Exception):
    """Base error for strict storage."""


class StorageUnavailable(StorageError):
    """The store cannot be locked or created safely; nothing was changed."""


class CorruptRecord(StorageError):
    """A record is unreadable, malformed or from a future version."""


def ensure_private_dir(directory: Path, *, parents: bool = True) -> None:
    """Create ``directory`` private, creating missing ancestors private too.

    Ancestors are created one by one because ``mkdir(parents=True)`` ignores their
    mode. ``parents=False`` requires the parent to exist instead of recreating it.
    """
    if directory.is_symlink():
        raise StorageUnavailable(f"{directory} is a symlink; refusing to use it")
    path = Path(os.path.abspath(directory))
    missing = []
    while not path.exists():
        missing.append(path)
        if path.parent == path:
            break
        path = path.parent
    try:
        if not parents and len(missing) > 1:
            raise FileNotFoundError(f"parent of {directory} does not exist")
        for ancestor in reversed(missing):
            ancestor.mkdir(mode=0o700, exist_ok=True)
            os.chmod(ancestor, 0o700)
        os.chmod(directory, 0o700)
    except OSError as exc:
        raise StorageUnavailable(f"cannot create {directory}: {exc}") from exc


@contextlib.contextmanager
def exclusive_lock(directory: Path, *, parents: bool = True) -> Iterator[int]:
    """Hold the directory's cross-process lock; refuse rather than run unlocked.

    ``parents=False`` requires an existing parent instead of recreating it.
    """
    if fcntl is None:
        raise StorageUnavailable("cross-process locking is unavailable on this platform")
    ensure_private_dir(directory, parents=parents)
    try:
        directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW)
    except OSError as exc:
        raise StorageUnavailable(f"cannot open {directory} safely: {exc}") from exc
    try:
        try:
            # Separate creation from opening an existing lock: concurrent
            # openat(O_CREAT) reported ENOENT on macOS even with a stable
            # directory inode and a present lock. Never retry a missing or
            # replaced lock after the exclusive-create decision.
            try:
                fd = os.open(".lock", os.O_RDWR | os.O_CREAT | os.O_EXCL | _NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=directory_fd)
            except FileExistsError:
                fd = os.open(".lock", os.O_RDWR | _NOFOLLOW | os.O_NONBLOCK,
                             dir_fd=directory_fd)
        except OSError as exc:
            raise StorageUnavailable(f"cannot open the lock in {directory}: {exc}") from exc
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise StorageUnavailable(f"the lock in {directory} is not a regular file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                raise StorageUnavailable(f"cannot lock {directory}: {exc}") from exc
            yield directory_fd
        finally:
            os.close(fd)
    finally:
        os.close(directory_fd)


def read_document(path: Path, *, versions: tuple[int, ...]) -> dict | None:
    """The JSON document at ``path``, or ``None`` when it does not exist.

    ``versions`` are the schema versions this reader understands; a missing
    ``version`` counts as 1 (records written before versions were kept).
    """
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise CorruptRecord(f"{path} is a symlink; refusing") from exc
        raise CorruptRecord(f"cannot read {path}: {exc}; refusing") from exc
    try:
        with os.fdopen(fd, "r", encoding="utf-8") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise CorruptRecord(f"record at {path} is not a regular file; refusing")
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        raise CorruptRecord(f"unreadable record at {path}: {exc}; refusing") from exc
    if not isinstance(data, dict):
        raise CorruptRecord(f"record at {path} is not a mapping; refusing")
    version = data.get("version", 1)
    if type(version) is not int or version not in versions:
        raise CorruptRecord(
            f"record at {path} has version {version!r}; this Garuda reads {versions}; refusing"
        )
    return data


def read_private_bytes(directory_fd: int, name: str, *, durable: bool = False) -> bytes:
    """Read a private regular source/backup through its owned directory."""
    if Path(name).name != name or name in (".", ".."):
        raise StorageUnavailable("private record name must be a single filename")
    fd = None
    try:
        fd = os.open(name, os.O_RDONLY | _NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise StorageUnavailable(f"source/backup {name} is not an owner-only regular file")
        handle = os.fdopen(fd, "rb")
        fd = None
        with handle:
            raw = handle.read()
            if durable:
                os.fsync(handle.fileno())
            return raw
    except OSError as exc:
        raise StorageUnavailable(f"cannot read private source/backup {name}: {exc}") from exc
    finally:
        if fd is not None:
            os.close(fd)


def preserve_private_backup(directory_fd: int, name: str, raw: bytes) -> None:
    """Durably create or verify an exact private archive; never overwrite ambiguity."""
    if Path(name).name != name or name in (".", ".."):
        raise StorageUnavailable("backup name must be a single filename")
    try:
        try:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                         0o600, dir_fd=directory_fd)
        except FileExistsError:
            if read_private_bytes(directory_fd, name, durable=True) != raw:
                raise StorageUnavailable(f"backup {name} differs from source; preserve it") from None
        else:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
        os.fsync(directory_fd)
    except OSError as exc:
        raise StorageUnavailable(f"cannot preserve backup {name}: {exc}") from exc


def write_locked_document(directory_fd: int, path: Path, document: dict) -> None:
    """Publish in the locked directory descriptor, with no pathname redirection."""
    temporary = f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        bound = os.fstat(directory_fd)
        current = path.parent.stat(follow_symlinks=False)
        if (current.st_dev, current.st_ino) != (bound.st_dev, bound.st_ino):
            raise StorageUnavailable("document directory changed before publication; refusing")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW,
                     0o600, dir_fd=directory_fd)
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(document, indent=2, sort_keys=True).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path.name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    except OSError as exc:
        raise StorageUnavailable(f"cannot publish {path}: {exc}; preserved artifacts remain") from exc


def write_document(path: Path, document: dict) -> None:
    """Replace ``path`` atomically and durably with ``document``."""
    ensure_private_dir(path.parent)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
    try:
        try:
            remaining = memoryview(json.dumps(document, indent=2, sort_keys=True).encode("utf-8"))
            while remaining:
                written = os.write(fd, remaining)
                if written <= 0:
                    raise OSError(errno.EIO, "document write made no progress")
                remaining = remaining[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        # Any failure (a short write, fsync, replace or an unserializable value)
        # leaves no temporary file behind.
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def remove_document(path: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)
