"""Lock an owned editing delegate session to its own copy (#1183).

With ``approvals.confined_copies: true`` every lead, worker and repair session of
an owned ``delegate`` step with ``mode: edit`` runs its harness under a Linux
Landlock ruleset (no privilege, no namespace) that allows writes only beneath:

- its own holder, ``<flow>/copies/<32 hex>`` (its copy ``work`` and its private
  temporary directory ``tmp``, which becomes the harness's ``TMPDIR``);
- the harness's own state directories, the minimal list in
  :data:`HARNESS_STATE` (Claude Code keeps its sessions and its credential
  refresh in ``~/.claude``; Codex in ``~/.codex``); a harness without an entry
  gets none;
- ``/dev/null`` (the file only).

Reads and execution are not restricted. The ruleset is applied by a small
launcher (:func:`main`) between ``fork`` and ``exec`` of the harness, in the
owned worker; it is inherited by every descendant and cannot be lifted, and no
path a session can name (another copy, the progress file, ``/proc/<pid>/root``
of another process) resolves to anything it allows. A launcher that cannot apply
it exits 126 without starting the harness: never a silent fallback.

Only standard-library imports here: the launcher runs before the harness, in a
fresh ``python -I``.
"""

from __future__ import annotations

import contextlib
import contextvars
import ctypes
import hashlib
import json
import os
import stat
import sys
from pathlib import Path

#: The typed refusal when the setting is on but this host cannot confine a session.
UNAVAILABLE = "flow.copy_confinement_unavailable"
#: The spec's version; a request names it.
SPEC_VERSION = 1
#: Per harness (runtime id): the state directories under ``HOME`` it must write, and
#: nothing else. Measured (``strace``) on Claude Code 2.x through claude-agent-acp:
#: sessions, projects, backups, plugin and model caches and the OAuth credential
#: refresh all live in ``~/.claude``; its MCP logs in ``~/.cache/claude-cli-nodejs``.
#: ``~/.claude.json`` is saved by a temporary file and rename in ``HOME`` itself,
#: which a ruleset cannot allow without allowing all of ``HOME``: the save is
#: skipped (its lock directory is refused) and the session continues.
HARNESS_STATE: dict[str, tuple[str, ...]] = {
    "claude": (".claude", ".cache/claude-cli-nodejs"),
    "codex": (".codex",),
}
#: Files (not directories) every session may write.
WRITABLE_FILES = ("/dev/null",)

# Landlock (include/uapi/linux/landlock.h). The syscall numbers are the same on
# every architecture.
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_WRITE_FILE = 1 << 1
#: ABI 1's write rights: write a file, remove a directory or file, make a character
#: device, directory, regular file, socket, FIFO, block device or symlink.
_ABI1_WRITES = _WRITE_FILE | sum(1 << bit for bit in range(4, 13))
_REFER = 1 << 13  # ABI 2: link or rename across directories (refused always on ABI 1)
_TRUNCATE = 1 << 14  # ABI 3

_ACTIVE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "garuda_copy_confinement", default=None)


class ConfinementUnavailable(Exception):
    """This host or this configuration cannot confine a session to its copy."""

    code = UNAVAILABLE


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def _linux() -> bool:
    """Whether the kernel itself is Linux (``uname``, not ``sys.platform``, which a
    test may pretend): the Landlock syscall numbers mean nothing elsewhere."""
    return os.uname().sysname == "Linux"


def landlock_abi() -> int:
    """The kernel's Landlock ABI version; 0 when there is none (not Linux, an older
    kernel, or Landlock not in the LSM list)."""
    if not _linux():
        return 0
    try:
        libc = _libc()
        abi = libc.syscall(ctypes.c_long(_CREATE_RULESET), None, ctypes.c_size_t(0),
                           ctypes.c_uint32(_CREATE_RULESET_VERSION))
    except (OSError, AttributeError):
        return 0
    return abi if isinstance(abi, int) and abi > 0 else 0


def unavailable_reason() -> str | None:
    """Why no session can be confined on this host, or None."""
    if not _linux():
        return (f"this host ({os.uname().sysname}) has no Landlock; copy confinement needs "
                "Linux 5.13 or later with Landlock enabled")
    if landlock_abi() < 1:
        return ("this Linux kernel offers no Landlock (it needs Linux 5.13 or later with "
                "landlock in /sys/kernel/security/lsm)")
    return None


def refusal_message(reason: str) -> str:
    return (f"approvals.confined_copies is on, but this flow's delegate sessions cannot be "
            f"locked to their own copies: {reason}; nothing was started. Run on a Linux host "
            "with Landlock, or turn approvals.confined_copies off in your user garuda.yaml")


def state_directories(runtime_id: str | None, home: str | None) -> list[str]:
    """The harness's state directories that exist (real paths), from :data:`HARNESS_STATE`."""
    if not home or not os.path.isabs(home):
        return []
    found = []
    for relative in HARNESS_STATE.get(str(runtime_id or ""), ()):
        path = os.path.realpath(os.path.join(home, relative))
        if os.path.isdir(path):
            found.append(path)
    return found


def state_conflict(runtime_ids, protected, home: str | None = None) -> str | None:
    """Why a harness's state directory would let a session write ``protected`` (the
    sessions root holding every flow's copies and records, the workspace), or None."""
    home = os.environ.get("HOME") if home is None else home
    for runtime_id in runtime_ids:
        for allowed in state_directories(runtime_id, home):
            for path in protected:
                if not path:
                    continue
                real = os.path.realpath(path)
                if real == allowed or real.startswith(allowed.rstrip(os.sep) + os.sep):
                    return (f"the {runtime_id} harness writes its state in {allowed}, which "
                            f"holds {real}")
    return None


def session_spec(holder: str | os.PathLike, runtime_id: str | None, *, protected=(),
                 home: str | None = None) -> dict:
    """The confinement of one session whose holder is ``holder`` (``<flow>/copies/<name>``,
    holding ``work`` and ``tmp``). Raises :class:`ConfinementUnavailable`."""
    reason = unavailable_reason()
    if reason is None:
        reason = state_conflict([runtime_id], protected, home)
    if reason is not None:
        raise ConfinementUnavailable(reason)
    home = os.environ.get("HOME") if home is None else home
    holder = os.path.realpath(holder)
    return {"version": SPEC_VERSION, "write": [holder, *state_directories(runtime_id, home)],
            "files": list(WRITABLE_FILES), "tmp": os.path.join(holder, "tmp")}


def valid_spec(spec, holder: str) -> bool:
    """Whether ``spec`` confines a session to ``holder`` first, and nothing Garuda's."""
    return (isinstance(spec, dict) and spec.get("version") == SPEC_VERSION
            and isinstance(spec.get("write"), list) and spec["write"][:1] == [holder]
            and all(isinstance(p, str) and os.path.isabs(p) for p in spec["write"])
            and spec.get("files") == list(WRITABLE_FILES)
            and spec.get("tmp") == os.path.join(holder, "tmp"))


def apply(spec: dict) -> int:
    """Restrict this process (and every later descendant) to ``spec``; the ABI used.
    Raises ``OSError`` when the kernel refuses any part."""
    abi = landlock_abi()
    if abi < 1:
        raise OSError("Landlock is unavailable")
    libc = _libc()
    handled = _ABI1_WRITES | (_REFER if abi >= 2 else 0) | (_TRUNCATE if abi >= 3 else 0)
    file_rights = _WRITE_FILE | (_TRUNCATE if abi >= 3 else 0)
    attr = ctypes.c_uint64(handled)
    ruleset = libc.syscall(ctypes.c_long(_CREATE_RULESET), ctypes.byref(attr),
                           ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset failed")
    try:
        for path, rights in ([(p, handled) for p in spec["write"]]
                             + [(p, file_rights) for p in spec["files"]]):
            descriptor = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                beneath = (ctypes.c_uint8 * 12).from_buffer_copy(
                    rights.to_bytes(8, sys.byteorder) + descriptor.to_bytes(4, sys.byteorder))
                if libc.syscall(ctypes.c_long(_ADD_RULE), ctypes.c_int(ruleset),
                                ctypes.c_int(_RULE_PATH_BENEATH), ctypes.byref(beneath),
                                ctypes.c_uint32(0)) != 0:
                    raise OSError(ctypes.get_errno(), f"landlock_add_rule failed for {path}")
            finally:
                os.close(descriptor)
        if libc.prctl(ctypes.c_int(_PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), ctypes.c_ulong(0),
                      ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS failed")
        if libc.syscall(ctypes.c_long(_RESTRICT_SELF), ctypes.c_int(ruleset),
                        ctypes.c_uint32(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(ruleset)
    return abi


_BOOT = ("import sys;sys.path.insert(0,sys.argv[1]);"
         "from garuda.runtime.copy_confinement import main;main(sys.argv[2:])")


def wrap(argv, spec: dict) -> list[str]:
    """``argv`` started through the confining launcher."""
    return [sys.executable, "-I", "-c", _BOOT, str(Path(__file__).resolve().parents[2]),
            json.dumps(spec, sort_keys=True), *argv]


def launch_argv(argv) -> list[str]:
    """``argv`` as this context launches a harness: confined inside :func:`confining`."""
    spec = _ACTIVE.get()
    return wrap(argv, spec) if spec is not None else list(argv)


@contextlib.contextmanager
def confining(spec: dict):
    """Every ACP harness this context launches runs confined to ``spec``."""
    token = _ACTIVE.set(spec)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def main(args) -> None:
    """The launcher: ``<spec json> <argv...>``. Applies the ruleset, then execs."""
    try:
        spec = json.loads(args[0])
        target = list(args[1:])
        if not target:
            raise ValueError("no command")
        os.makedirs(spec["tmp"], mode=0o700, exist_ok=True)
        os.environ["TMPDIR"] = spec["tmp"]
        apply(spec)
    except Exception as exc:  # noqa: BLE001 - never start the harness unconfined
        sys.stderr.write(f"garuda: {UNAVAILABLE}: the session could not be confined to its "
                         f"copy ({type(exc).__name__}: {exc}); its harness was not started\n")
        sys.stderr.flush()
        os._exit(126)
    try:
        os.execvp(target[0], target)
    except OSError as exc:
        sys.stderr.write(f"garuda: cannot start {target[0]}: {exc}\n")
        sys.stderr.flush()
        os._exit(127)


# -- freezing a copy -----------------------------------------------------------------------


def freeze(path: str | os.PathLike) -> None:
    """Make a closed session's copy read-only: no write bit on any file or directory
    beneath ``path`` (symlinks are not followed)."""
    root = Path(path)
    for current, dirs, files in os.walk(root, topdown=False, followlinks=False):
        for name in files:
            entry = os.path.join(current, name)
            info = os.lstat(entry)
            if stat.S_ISREG(info.st_mode):
                os.chmod(entry, stat.S_IMODE(info.st_mode) & ~0o222)
        for name in dirs:
            entry = os.path.join(current, name)
            info = os.lstat(entry)
            if stat.S_ISDIR(info.st_mode):
                os.chmod(entry, stat.S_IMODE(info.st_mode) & ~0o222)
    info = os.lstat(root)
    if stat.S_ISDIR(info.st_mode):
        os.chmod(root, stat.S_IMODE(info.st_mode) & ~0o222)


def thaw(path: str | os.PathLike) -> None:
    """Give the owner write access back on every directory beneath ``path`` (to delete
    it); never raises."""
    for current, dirs, _files in os.walk(path, topdown=True, followlinks=False):
        for entry in [current, *(os.path.join(current, name) for name in dirs)]:
            try:
                info = os.lstat(entry)
                if stat.S_ISDIR(info.st_mode):
                    os.chmod(entry, stat.S_IMODE(info.st_mode) | 0o700)
            except OSError:
                pass


def copy_digest(path: str | os.PathLike) -> str:
    """A digest of everything beneath ``path``: each entry's relative name, type, mode
    and content (a file's bytes, a symlink's target), in name order."""
    root = os.fspath(path)
    digest = hashlib.sha256()
    info = os.lstat(root)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(root)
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


# -- Garuda-only progress rows -------------------------------------------------------------


def seal_origin(flow_session: str, step_id: str, attempt: int) -> str:
    """The first link of an attempt's progress chain."""
    return "sha256:" + hashlib.sha256(
        f"garuda-progress:{flow_session}:{step_id}:{attempt}".encode()).hexdigest()


def seal(previous: str, row: dict) -> str:
    """The chain link after ``row`` (without its own ``seal``)."""
    body = json.dumps({k: v for k, v in row.items() if k != "seal"}, sort_keys=True,
                      ensure_ascii=False, default=str)
    return "sha256:" + hashlib.sha256(f"{previous}\n{body}".encode("utf-8", "surrogatepass")).hexdigest()


def sealed_rows(rows: list[dict], origin: str, head) -> list[dict] | None:
    """``rows`` when every one carries the next link of the chain from ``origin`` and
    the last link is ``head`` (the attempt's receipt holds it); else None."""
    if not isinstance(head, str) or not rows:
        return None
    link = origin
    for row in rows:
        link = seal(link, row)
        if row.get("seal") != link:
            return None
    return rows if link == head else None
