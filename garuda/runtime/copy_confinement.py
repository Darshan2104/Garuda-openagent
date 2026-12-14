"""Lock an owned editing delegate session to its own copy (#1183).

With ``approvals.confined_copies: true`` every lead, worker and repair session of
an owned ``delegate`` step with ``mode: edit`` runs its harness behind two locks,
both applied by a small launcher (:func:`main`) in the owned worker before the
harness starts, both inherited by every descendant, neither one liftable:

1. **Namespaces.** Its own unprivileged user, mount and PID namespaces (the uid
   and gid map to themselves, so ``HOME`` and the harness's login still work; the
   network is shared). Inside, every mount is read-only, except:

   - its own holder, ``<flow>/copies/<32 hex>`` (its copy ``work``, its temporary
     directory ``tmp`` that becomes ``TMPDIR``, and its harness state ``state``);
   - the harness's state (:data:`HARNESS_STATE`): each entry of a state directory
     where the harness keeps its sessions, caches and databases is covered by a
     private, empty one of the same kind in the holder. The rest of the directory
     (its login, settings, hooks, plugins, ``CLAUDE.md``) stays the real one,
     read-only and live (a login another process refreshes is seen at once). What
     a session writes is its own and is deleted with its holder; it never
     reaches the user's real directory.

   Hidden behind an empty read-only directory: every other copy of the flow, the
   sessions root (every flow's records and progress files), the lease and quota
   recovery roots, ``/run/user/<uid>`` (the session bus, the user's systemd,
   keyring and agent sockets) and screen's socket directory; every other unix
   socket the launch can see in ``/run``, ``/tmp``, ``/var/tmp`` and ``HOME`` (two
   levels down), the Docker socket and every socket an environment variable names
   are covered by ``/dev/null``. Those variables (``SSH_AUTH_SOCK``,
   ``DBUS_SESSION_BUS_ADDRESS``, ``XDG_RUNTIME_DIR``, ``TMUX``, ...) are unset. A
   fresh ``/proc`` shows only the session's own processes: no other process can
   be signalled, traced or read through ``/proc``. A seccomp filter refuses every
   new unix-domain socket (``socket(AF_UNIX, ...)``), so no same-uid service is
   reachable by path or by an abstract name either.

2. **Landlock** on top (ABI 1 or later): writes only beneath the holder, the
   state directories and ``/dev/null``.

Reads and execution are not restricted, and the network (TCP, UDP) is shared.
The harness login stays the real file, read-only and live, never a copy: a
refreshed OAuth token that could not be saved would leave the stored one stale.

A launcher that cannot apply any part exits 126 without starting the harness:
never a silent fallback. :func:`unavailable_reason` tries the namespaces for real
in a child process, so a host that blocks them refuses before anything starts.

Only standard-library imports here: the launcher runs before the harness, in a
fresh ``python -I``.
"""

from __future__ import annotations

import contextlib
import contextvars
import ctypes
import errno as _errno
import hashlib
import json
import os
import platform
import signal
import stat
import subprocess
import sys
from pathlib import Path

from garuda.workspace import snapshot_proto as snap

#: The typed refusal when the setting is on but this host cannot confine a session.
UNAVAILABLE = "flow.copy_confinement_unavailable"
#: The spec's version; a request names it.
SPEC_VERSION = 2


def _harness_state() -> dict[str, tuple[tuple[str, str, frozenset | tuple], ...]]:
    """:data:`HARNESS_STATE` from ``harness_state.json`` beside this module: vendor
    directory and entry names are shipped data, like the vendor manifests in
    ``garuda/acp/builtin``, never Python string constants. Only names: nothing here
    (or anywhere) opens or reads an entry, it is only mounted read-only or covered."""
    with open(Path(__file__).with_name("harness_state.json"), encoding="utf-8") as handle:
        data = json.load(handle)
    return {runtime_id: tuple((entry["path"], entry["rule"],
                               frozenset(entry["names"]) if entry["rule"] != "all" else ())
                              for entry in entries)
            for runtime_id, entries in data.items()}


#: Per harness (runtime id): its state directories under ``HOME``, each with which
#: existing entries are the session's own: ``("only", names)``, ``("except",
#: names)``, or ``("all", ())`` for the whole directory. A harness without an
#: entry gets none.
#:
#: - ``claude``: ``~/.claude`` ``only`` Claude Code's sessions, transcripts, shell
#:   snapshots, session environments, caches and other state (measured with
#:   ``strace`` through claude-agent-acp) are the session's own, empty. Every other
#:   entry (its login, ``settings*.json``, ``CLAUDE.md``, hooks, commands, agents,
#:   skills, plugins) stays read-only, and no new entry can be made. Its Node cache
#:   directory is the session's own as a whole.
#: - ``codex``: the Codex home ``except`` its login, configuration and instructions,
#:   which stay read-only; every other existing entry (its SQLite state, sessions,
#:   logs, ``tmp``) is the session's own, starting empty.
HARNESS_STATE = _harness_state()
#: Files (not directories) every session may write.
WRITABLE_FILES = ("/dev/null",)
#: Environment variables that name a same-uid service; unset in a confined session.
SERVICE_VARIABLES = (
    "SSH_AUTH_SOCK", "SSH_AGENT_PID", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR", "TMUX",
    "TMUX_PANE", "STY", "WINDOW", "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY",
    "GPG_AGENT_INFO", "DOCKER_HOST", "VSCODE_IPC_HOOK_CLI", "GARUDA_WEB_TOKEN")
_SPEC_KEYS = frozenset({"version", "holder", "write", "state", "hide", "files", "tmp"})

# Landlock (include/uapi/linux/landlock.h). The syscall numbers are the same on
# every architecture, as are open_tree and move_mount.
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_CREATE_RULESET_VERSION = 1
_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38
_PR_SET_PDEATHSIG = 1
_PR_SET_SECCOMP, _SECCOMP_MODE_FILTER = 22, 2
_WRITE_FILE = 1 << 1
#: ABI 1's write rights: write a file, remove a directory or file, make a character
#: device, directory, regular file, socket, FIFO, block device or symlink.
_ABI1_WRITES = _WRITE_FILE | sum(1 << bit for bit in range(4, 13))
_REFER = 1 << 13  # ABI 2: link or rename across directories (refused always on ABI 1)
_TRUNCATE = 1 << 14  # ABI 3

_OPEN_TREE, _MOVE_MOUNT = 428, 429
_OPEN_TREE_CLONE, _AT_RECURSIVE, _MOVE_MOUNT_F_EMPTY_PATH = 1, 0x8000, 4
_AT_SYMLINK_NOFOLLOW = 0x100
_MOVE_MOUNT_T_SYMLINKS = 0x10
_AT_FDCWD = -100
_MS_RDONLY, _MS_NOSUID, _MS_NODEV, _MS_NOEXEC = 1, 2, 4, 8
_MS_REMOUNT, _MS_BIND, _MS_REC, _MS_PRIVATE = 32, 4096, 16384, 1 << 18
#: Per-mount options a remount must keep (a namespace cannot clear a locked one).
_KEPT = {"nosuid": _MS_NOSUID, "nodev": _MS_NODEV, "noexec": _MS_NOEXEC, "noatime": 1024,
         "nodiratime": 2048, "relatime": 1 << 21, "strictatime": 1 << 24}
#: seccomp: (audit arch, socket syscall number, socketpair syscall number) per machine.
_SECCOMP_ARCH = {"x86_64": (0xC000003E, 41, 53), "aarch64": (0xC00000B7, 198, 199)}
#: io_uring_setup, io_uring_enter, io_uring_register (the same on both machines).
_IO_URING_FIRST, _IO_URING_LAST = 425, 427
_SOCK_STREAM, _SOCK_NONBLOCK, _SOCK_CLOEXEC = 1, 0x800, 0x80000
#: Forced into every confined launch: a confined Codex must never reach a token
#: endpoint (it cannot save a rotated refresh token, so posting one loses the login).
REFRESH_OVERRIDES = {"CODEX_REFRESH_TOKEN_URL_OVERRIDE": "http://127.0.0.1:9/"}

_ACTIVE: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "garuda_copy_confinement", default=None)
_PROBED: list = []


class ConfinementUnavailable(Exception):
    """This host or this configuration cannot confine a session to its copy."""

    code = UNAVAILABLE


def _libc():
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mount.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulong,
                           ctypes.c_char_p]
    return libc


def _linux() -> bool:
    """Whether the kernel itself is Linux (``uname``, not ``sys.platform``, which a
    test may pretend): the syscall numbers here mean nothing elsewhere."""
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


_PROBE = ("import sys;sys.path.insert(0,sys.argv[1]);"
          "from garuda.runtime.copy_confinement import _probe;_probe()")


def namespace_problem() -> str | None:
    """Why this host cannot give a session its own user, mount and PID namespaces,
    tried for real in a child process (a sysctl, an AppArmor restriction or a
    container may block them); None when they work. Cached for the process."""
    if not _PROBED:
        try:
            done = subprocess.run(
                [sys.executable, "-I", "-c", _PROBE, str(Path(__file__).resolve().parents[2])],
                capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            problem = None if done.returncode == 0 and done.stdout.strip() == "ok" else (
                (done.stderr.strip().splitlines() or [f"exit {done.returncode}"])[-1][:300])
        except (OSError, subprocess.SubprocessError) as exc:
            problem = f"{type(exc).__name__}: {exc}"[:300]
        _PROBED.append(problem)
    return _PROBED[0]


def unavailable_reason() -> str | None:
    """Why no session can be confined on this host, or None."""
    if not _linux():
        return (f"this host ({os.uname().sysname}) has neither Landlock nor Linux "
                "namespaces; copy confinement needs Linux 5.13 or later")
    if landlock_abi() < 1:
        return ("this Linux kernel offers no Landlock (it needs Linux 5.13 or later with "
                "landlock in /sys/kernel/security/lsm)")
    if platform.machine() not in _SECCOMP_ARCH:
        return f"copy confinement supports x86_64 and aarch64, not {platform.machine()}"
    problem = namespace_problem()
    if problem is not None:
        return ("unprivileged user namespaces are blocked on this host (a sysctl such as "
                "kernel.unprivileged_userns_clone or user.max_user_namespaces, or an "
                f"AppArmor restriction): {problem}")
    return None


def refusal_message(reason: str) -> str:
    return (f"approvals.confined_copies is on, but this flow's delegate sessions cannot be "
            f"locked to their own copies: {reason}; nothing was started. Run on a Linux host "
            "with Landlock and unprivileged user namespaces, or turn approvals.confined_copies "
            "off in your user garuda.yaml")


def state_directories(runtime_id: str | None,
                      home: str | None) -> list[tuple[str, list[str] | None]]:
    """The harness's state directories that exist (real paths), each with its existing
    entries that are a session's own (``None``: the whole directory), from
    :data:`HARNESS_STATE`."""
    if not home or not os.path.isabs(home):
        return []
    found: list[tuple[str, list[str] | None]] = []
    for relative, rule, names in HARNESS_STATE.get(str(runtime_id or ""), ()):
        path = os.path.realpath(os.path.join(home, relative))
        if not os.path.isdir(path):
            continue
        if rule == "all":
            found.append((path, None))
            continue
        try:
            entries = sorted(os.listdir(path))
        except OSError:
            continue
        found.append((path, [name for name in entries
                             if (name in names) == (rule == "only")]))
    return found


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def state_conflict(runtime_ids, protected, home: str | None = None) -> str | None:
    """Why a harness's state directory overlaps ``protected`` (the sessions root
    holding every flow's copies and records, the workspace) in either direction, or
    None: a state directory is replaced by a session's own, so neither may hold the
    other."""
    home = os.environ.get("HOME") if home is None else home
    for runtime_id in runtime_ids:
        for allowed, _private in state_directories(runtime_id, home):
            for path in protected:
                if not path:
                    continue
                real = os.path.realpath(path)
                if _within(real, allowed) or _within(allowed, real):
                    return (f"the {runtime_id} harness keeps its state in {allowed}, which "
                            f"overlaps {real}")
    return None


def _sockets(root: str, depth: int) -> list[str]:
    """Unix sockets beneath ``root``, ``depth`` levels down (symlinks not followed)."""
    found: list[str] = []
    try:
        entries = list(os.scandir(root))
    except OSError:
        return found
    for entry in entries:
        try:
            if stat.S_ISSOCK(entry.stat(follow_symlinks=False).st_mode):
                found.append(entry.path)
            elif depth > 1 and entry.is_dir(follow_symlinks=False):
                found.extend(_sockets(entry.path, depth - 1))
        except OSError:
            continue
    return found


def _named_sockets(environ) -> list[str]:
    """Sockets an environment variable names (``unix:path=...``, ``path,pid,n``)."""
    found = []
    for value in environ.values():
        for part in str(value).replace(";", ",").split(","):
            path = part.split("unix:path=", 1)[-1].split(",", 1)[0]
            if os.path.isabs(path):
                with contextlib.suppress(OSError, ValueError):
                    if stat.S_ISSOCK(os.stat(path).st_mode):
                        found.append(path)
    return found


def hidden_paths(holder: str, hidden=(), home: str | None = None, environ=None) -> list[str]:
    """What a session with holder ``holder`` must not see: every other copy, Garuda's
    roots in ``hidden``, the user's runtime and service directories, and every unix
    socket found. Real paths, shortest first."""
    environ = os.environ if environ is None else environ
    uid = os.getuid()
    paths = [os.path.dirname(holder)]
    for root in [*hidden, f"/run/user/{uid}", "/run/screen", "/var/run/screen"]:
        if root and os.path.isdir(root):
            paths.append(os.path.realpath(root))
    sockets = ["/run/docker.sock", "/var/run/docker.sock", *_named_sockets(environ)]
    for root, depth in (("/run", 2), ("/tmp", 2), ("/var/tmp", 2), (home or "", 2)):
        if root and os.path.isabs(root):
            sockets.extend(_sockets(root, depth))
    for path in sockets:
        with contextlib.suppress(OSError):
            if stat.S_ISSOCK(os.stat(path).st_mode):
                paths.append(os.path.realpath(path))
    return sorted({path for path in paths if not _within(path, holder)},
                  key=lambda p: (len(p), p))


def session_spec(holder: str | os.PathLike, runtime_id: str | None, *, protected=(),
                 hidden=(), home: str | None = None) -> dict:
    """The confinement of one session whose holder is ``holder`` (``<flow>/copies/<name>``,
    holding ``work`` and ``tmp``). ``protected`` must not overlap a harness state
    directory; ``hidden`` (Garuda's own roots) is hidden from the session. Raises
    :class:`ConfinementUnavailable`."""
    reason = unavailable_reason()
    if reason is None:
        reason = state_conflict([runtime_id], protected, home)
    if reason is not None:
        raise ConfinementUnavailable(reason)
    home = os.environ.get("HOME") if home is None else home
    holder = os.path.realpath(holder)
    return {"version": SPEC_VERSION, "holder": holder, "write": [holder],
            "state": [{"path": path, "private": private}
                      for path, private in state_directories(runtime_id, home)],
            "hide": hidden_paths(holder, hidden, home),
            "files": list(WRITABLE_FILES), "tmp": os.path.join(holder, "tmp")}


def own_state(holder: str) -> str:
    """Where a session's private copies of the harness state live: always
    ``<holder>/state``, derived and never taken from a spec."""
    return os.path.join(holder, "state")


def _plain(name) -> bool:
    return (isinstance(name, str) and name not in ("", ".", "..") and os.sep not in name
            and "\0" not in name)


def valid_spec(spec, holder: str) -> bool:
    """Whether ``spec`` confines a session to ``holder`` and nothing more: the holder
    is its only write root, its sibling copies are hidden, and each state directory
    is a plain absolute path apart from the holder. The private state root is always
    :func:`own_state` and never read from a spec: a spec that names one is refused."""
    if not (isinstance(spec, dict) and set(spec) == _SPEC_KEYS
            and spec.get("version") == SPEC_VERSION and spec.get("holder") == holder
            and spec.get("write") == [holder] and spec.get("files") == list(WRITABLE_FILES)
            and spec.get("tmp") == os.path.join(holder, "tmp")
            and isinstance(spec.get("hide"), list) and isinstance(spec.get("state"), list)):
        return False
    if not all(isinstance(p, str) and os.path.isabs(p) for p in spec["hide"]):
        return False
    if os.path.dirname(holder) not in spec["hide"]:
        return False
    copies = os.path.dirname(holder)
    for entry in spec["state"]:
        if not (isinstance(entry, dict) and set(entry) == {"path", "private"}
                and isinstance(entry["path"], str) and os.path.isabs(entry["path"])
                and not _within(entry["path"], holder) and not _within(holder, entry["path"])
                # never a sibling copy, the spec files beside the holder, or a hidden path
                and not _within(entry["path"], copies)
                and not any(_within(entry["path"], hidden) for hidden in spec["hide"])
                and (entry["private"] is None or (isinstance(entry["private"], list)
                                                  and all(map(_plain, entry["private"]))))):
            return False
    return True


# -- the launcher --------------------------------------------------------------------------


def apply(spec: dict) -> int:
    """Restrict this process (and every later descendant) with Landlock to writes
    beneath the holder, the state directories and ``/dev/null``; the ABI used.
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
    roots = [*spec["write"], *(entry["path"] for entry in spec.get("state", ()))]
    try:
        for path, rights in ([(p, handled) for p in roots]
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
        _no_new_privs(libc)
        if libc.syscall(ctypes.c_long(_RESTRICT_SELF), ctypes.c_int(ruleset),
                        ctypes.c_uint32(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self failed")
    finally:
        os.close(ruleset)
    return abi


def _no_new_privs(libc) -> None:
    if libc.prctl(ctypes.c_int(_PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), ctypes.c_ulong(0),
                  ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS failed")


class _SockFilter(ctypes.Structure):
    _fields_ = [("code", ctypes.c_uint16), ("jt", ctypes.c_uint8), ("jf", ctypes.c_uint8),
                ("k", ctypes.c_uint32)]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def unix_socket_filter(machine: str | None = None) -> list[tuple[int, int, int, int]]:
    """The seccomp program: ``socket(AF_UNIX, ...)`` and a non-stream
    ``socketpair(AF_UNIX, ...)`` fail with EACCES, so does every io_uring call; any other
    architecture's system call (an x86 32-bit one) kills the process, an x32 one fails."""
    arch, socket_nr, pair_nr = _SECCOMP_ARCH[machine or platform.machine()]
    load, jeq, jgt, jge, and_, ret = 0x20, 0x15, 0x25, 0x35, 0x54, 0x06
    allow, deny, kill = 0x7FFF0000, 0x00050000 | _errno.EACCES, 0x80000000
    # Rows are (code, true label, false label, k); None means the next row. A leading
    # string names a row. The first ten rows keep the layout the socket filter had.
    rows = [
        (load, None, None, 4),                    # the architecture
        (jeq, "nr", None, arch),
        (ret, None, None, kill),
        ("nr", load, None, None, 0),                   # the system call number
        (jge, "deny", None, 0x40000000),          # x32
        (jeq, "socket", "other", socket_nr),
        ("socket", load, None, None, 16),         # the domain
        (jeq, "deny", "allow", 1),                # AF_UNIX
        ("allow", ret, None, None, allow),
        ("deny", ret, None, None, deny),
        ("other", jeq, None, "uring", pair_nr),
        (load, None, None, 16),
        (jeq, None, "allow2", 1),                 # AF_UNIX
        (load, None, None, 24),                   # the type
        (and_, None, None, ~(_SOCK_NONBLOCK | _SOCK_CLOEXEC) & 0xFFFFFFFF),
        (jeq, "allow2", "deny2", _SOCK_STREAM),
        ("uring", jge, None, "allow2", _IO_URING_FIRST),
        (jgt, "allow2", "deny2", _IO_URING_LAST),
        ("allow2", ret, None, None, allow),
        ("deny2", ret, None, None, deny),
    ]
    labels: dict[str, int] = {}
    plain = []
    for row in rows:
        if isinstance(row[0], str):
            labels[row[0]] = len(plain)
            row = row[1:]
        plain.append(row)

    def jump(label, index):
        return 0 if label is None else labels[label] - index - 1

    return [(code, jump(true, i), jump(false, i), k)
            for i, (code, true, false, k) in enumerate(plain)]


def refuse_unix_sockets() -> None:
    """Install :func:`unix_socket_filter` on this process (and every descendant)."""
    libc = _libc()
    program = unix_socket_filter()
    filters = (_SockFilter * len(program))(*(_SockFilter(*row) for row in program))
    fprog = _SockFprog(len(program), filters)
    _no_new_privs(libc)
    if libc.prctl(ctypes.c_int(_PR_SET_SECCOMP), ctypes.c_ulong(_SECCOMP_MODE_FILTER),
                  ctypes.byref(fprog), ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
        raise OSError(ctypes.get_errno(), "seccomp filter refused")


def _check(result: int, what: str) -> int:
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, f"{what}: {os.strerror(error)}")
    return result


def _mount(libc, source, target, fstype, flags, data=None) -> None:
    _check(libc.mount(source and source.encode(), target.encode(), fstype and fstype.encode(),
                      flags, data and data.encode()), f"mount {target}")


def _clone(libc, path: str) -> int:
    """A detached recursive copy of the mount at ``path`` (a directory or a regular
    file, never a symlink), as a descriptor."""
    before = os.lstat(path)
    if not (stat.S_ISDIR(before.st_mode) or stat.S_ISREG(before.st_mode)):
        raise OSError(_errno.ELOOP, f"clone {path}: not a plain directory or file")
    descriptor = _check(libc.syscall(
        ctypes.c_long(_OPEN_TREE), ctypes.c_int(_AT_FDCWD), path.encode(),
        ctypes.c_uint(_OPEN_TREE_CLONE | _AT_RECURSIVE | _AT_SYMLINK_NOFOLLOW | os.O_CLOEXEC)),
        f"clone {path}")
    after = os.fstat(descriptor)
    if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
        os.close(descriptor)
        raise OSError(_errno.ESTALE, f"clone {path}: replaced while it was cloned")
    return descriptor


def _attach(libc, descriptor: int, target: str) -> None:
    _check(libc.syscall(ctypes.c_long(_MOVE_MOUNT), ctypes.c_int(descriptor), b"",
                        ctypes.c_int(_AT_FDCWD), target.encode(),
                        ctypes.c_uint(_MOVE_MOUNT_F_EMPTY_PATH | _MOVE_MOUNT_T_SYMLINKS)),
           f"attach {target}")
    os.close(descriptor)


def _unescape(field: str) -> str:
    for code, char in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
        field = field.replace(code, char)
    return field


def _mounts() -> list[tuple[str, list[str]]]:
    """Every mount point of this namespace with its per-mount options, in order."""
    found = []
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as handle:
        for line in handle:
            fields = line.split()
            found.append((_unescape(fields[4]), fields[5].split(",")))
    return found


def _read_only(libc, target: str, options: list[str]) -> None:
    flags = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    for option in set(options):
        flags |= _KEPT.get(option, 0)
    _mount(libc, None, target, None, flags)


def _all_read_only(libc) -> None:
    """Remount every mount read-only; one that cannot be is a failure, unless this
    user cannot reach it at all."""
    for target, options in _mounts():
        if "ro" in options:
            continue
        try:
            _read_only(libc, target, options)
        except OSError:
            try:
                os.stat(target)
            except PermissionError:
                continue  # unreachable for this user, so for the session too
            raise


def _remount_read_only(libc, target: str) -> None:
    options = [opts for point, opts in _mounts() if point == target]
    _read_only(libc, target, options[-1] if options else [])


def _enter_namespaces(libc) -> None:
    uid, gid = os.getuid(), os.getgid()
    os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS | os.CLONE_NEWPID)
    for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"),
                       ("gid_map", f"{gid} {gid} 1")):
        with open(f"/proc/self/{name}", "w", encoding="ascii") as handle:
            handle.write(text)
    _mount(libc, None, "/", None, _MS_REC | _MS_PRIVATE)


_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0) | os.O_CLOEXEC


def _identity(descriptor: int) -> tuple[int, int]:
    info = os.fstat(descriptor)
    return info.st_dev, info.st_ino


def _open_thawed(name: str, dir_fd: int | None) -> int:
    """Directory ``name`` (beneath ``dir_fd``) opened without following a symlink, its
    owner given rwx on it first through that very descriptor; a readable descriptor."""
    o_path = getattr(os, "O_PATH", 0)
    if not o_path:  # no O_PATH: an unreadable directory stays as it is
        descriptor = os.open(name, _DIRECTORY, dir_fd=dir_fd)
        try:
            os.fchmod(descriptor, stat.S_IMODE(os.fstat(descriptor).st_mode) | 0o700)
        except OSError:
            os.close(descriptor)
            raise
        return descriptor
    handle = os.open(name, o_path | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                     dir_fd=dir_fd)
    try:
        # fchmod refuses an O_PATH descriptor; its /proc link names exactly this inode
        os.chmod(f"/proc/self/fd/{handle}", stat.S_IMODE(os.fstat(handle).st_mode) | 0o700)
        return os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=handle)
    finally:
        os.close(handle)


def _listing(descriptor: int) -> tuple[list[str], list[str]]:
    """The directories (never a symlink to one) and everything else in ``descriptor``."""
    directories, others = [], []
    with os.scandir(descriptor) as entries:
        for entry in entries:
            (directories if entry.is_dir(follow_symlinks=False) else others).append(entry.name)
    return directories, others


def _thaw_walk(top: int, *, remove: bool) -> None:
    """Give the owner rwx on every directory beneath the open (thawed) directory
    ``top``, emptying each one too when ``remove``. Iterative and descriptor-based:
    each directory is opened from its parent's descriptor without following a
    symlink and chmodded through its own, at most two descriptors besides ``top`` are
    open at once, and each step back up through ``..`` is checked to land on the
    directory it came from, so neither depth nor a directory moved meanwhile makes it
    act on anything else. Raises ``OSError``; without ``remove`` an entry that cannot
    be opened is skipped."""
    current = os.dup(top)
    try:
        directories, others = _listing(current)
        if remove:
            for name in others:
                os.unlink(name, dir_fd=current)
        stack = [(_identity(current), directories, "")]
        while stack:
            _here, pending, name = stack[-1]
            if pending:
                child_name = pending.pop()
                try:
                    child = _open_thawed(child_name, current)
                except OSError:
                    if remove:
                        raise
                    continue
                try:
                    directories, others = _listing(child)
                    if remove:
                        for other in others:
                            os.unlink(other, dir_fd=child)
                    entry = (_identity(child), directories, child_name)
                except OSError:
                    os.close(child)
                    if remove:
                        raise
                    continue
                os.close(current)
                current = child
                stack.append(entry)
                continue
            stack.pop()
            if not stack:
                break
            parent = os.open("..", _DIRECTORY, dir_fd=current)
            os.close(current)
            current = parent
            if _identity(current) != stack[-1][0]:
                raise OSError(_errno.ESTALE, "a directory moved while it was thawed")
            if remove:
                os.rmdir(name, dir_fd=current)
    finally:
        os.close(current)


def _remove_beneath(parent: int, name: str) -> None:
    """Remove directory ``name`` (in ``parent``) and everything in it, whatever the
    last session left there: nothing is followed, however deep. Raises ``OSError``."""
    top = _open_thawed(name, parent)
    try:
        _thaw_walk(top, remove=True)
    finally:
        os.close(top)
    os.rmdir(name, dir_fd=parent)


def _fresh_state(holder: str) -> None:
    """``<holder>/state`` empty and new. The last session could write the holder, so
    whatever it left there (a symlink included) is removed without being followed."""
    state = own_state(holder)
    try:
        info = os.lstat(state)
    except FileNotFoundError:
        info = None
    if info is not None:
        if stat.S_ISDIR(info.st_mode):
            parent = os.open(holder, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                _remove_beneath(parent, os.path.basename(state))
            finally:
                os.close(parent)
        else:
            os.unlink(state)
    os.mkdir(state, 0o700)


def _make_own(path: str, directory: bool, holder: str) -> None:
    """A new, private, empty directory or file at ``path`` (beneath ``<holder>/state``).
    Each step is relative to a descriptor opened without following symlinks and
    creates exclusively, so nothing planted is ever entered or reused."""
    state = own_state(holder)
    parts = Path(os.path.relpath(path, state)).parts
    if not parts or parts[0] == ".." or any(part in ("", ".", "..") for part in parts):
        raise OSError(_errno.EINVAL, f"{path} is not beneath {state}")
    walk = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current = os.open(state, walk)
    try:
        for part in parts[:-1]:
            with contextlib.suppress(FileExistsError):
                os.mkdir(part, 0o700, dir_fd=current)
            following = os.open(part, walk, dir_fd=current)
            os.close(current)
            current = following
        if directory:
            os.mkdir(parts[-1], 0o700, dir_fd=current)
        else:
            os.close(os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                             | os.O_CLOEXEC, 0o600, dir_fd=current))
    finally:
        os.close(current)


def isolate(spec: dict) -> None:
    """In new user, mount and PID namespaces (the PID one for the next child): every
    mount read-only, the holder writable, each harness state entry covered by the
    session's own, every hidden path hidden. Raises on any failure."""
    libc = _libc()
    holder = spec["holder"]
    with contextlib.suppress(FileNotFoundError):
        if not stat.S_ISDIR(os.lstat(spec["tmp"]).st_mode):
            raise OSError(_errno.ENOTDIR, f"{spec['tmp']} is not a plain directory")
    os.makedirs(spec["tmp"], mode=0o700, exist_ok=True)
    _fresh_state(holder)
    covers = []  # (real path, its private one in the holder, directory?)
    for index, entry in enumerate(spec["state"]):
        root = os.path.join(own_state(holder), str(index))
        if entry["private"] is None:
            covers.append((entry["path"], root, True))
            continue
        for name in entry["private"]:
            real = os.path.join(entry["path"], name)
            if os.path.lexists(real):
                covers.append((real, os.path.join(root, name), os.path.isdir(real)))
    for _real, own, directory in covers:
        _make_own(own, directory, holder)
    _enter_namespaces(libc)
    held = _clone(libc, holder)
    owns = [(real, _clone(libc, own)) for real, own, _directory in covers]
    _all_read_only(libc)
    masks = []
    for path in spec["hide"]:
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            continue  # inside a path hidden already
        if stat.S_ISDIR(info.st_mode):
            _mount(libc, "tmpfs", path, "tmpfs", _MS_NOSUID | _MS_NODEV, "mode=0755,size=64k")
            masks.append(path)
        else:
            _mount(libc, "/dev/null", path, None, _MS_BIND)
            _remount_read_only(libc, path)
    os.makedirs(holder, exist_ok=True)  # only inside a mask: anything else is read-only
    for path in masks:
        _remount_read_only(libc, path)
    _attach(libc, held, holder)
    for real, clone in owns:
        _attach(libc, clone, real)


def _forward(child: int):
    def handler(signum, _frame):
        with contextlib.suppress(OSError):
            os.kill(child, signum)
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT,
                   signal.SIGUSR1, signal.SIGUSR2):
        signal.signal(signum, handler)


def _wait(child: int) -> int:
    """Reap every child until ``child`` exits; its exit code (128 + a signal)."""
    while True:
        try:
            pid, status = os.waitpid(-1, 0)
        except ChildProcessError:
            return 1
        except InterruptedError:
            continue
        if pid == child:
            code = os.waitstatus_to_exitcode(status)
            return 128 - code if code < 0 else code


_BOOT = ("import sys;sys.path.insert(0,sys.argv[1]);"
         "from garuda.runtime.copy_confinement import main;main(sys.argv[2:])")


def spec_path(holder: str) -> str:
    """Where the launcher's spec for ``holder`` lives: beside the holder, in the copies
    directory, which every session sees as an empty read-only mask. A session can
    neither read nor rewrite it; the holder itself is the session's to write."""
    return os.path.join(os.path.dirname(holder), f".{os.path.basename(holder)}.confine.json")


def wrap(argv, spec: dict) -> list[str]:
    """``argv`` started through the confining launcher. The spec (its hidden paths
    may be many) is written to :func:`spec_path`, which the launcher reads before
    anything of the session runs."""
    path = spec_path(spec["holder"])
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC
                         | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(spec, handle, sort_keys=True)
    return [sys.executable, "-I", "-c", _BOOT, str(Path(__file__).resolve().parents[2]),
            path, *argv]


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


def _refuse(exc: BaseException) -> None:
    sys.stderr.write(f"garuda: {UNAVAILABLE}: the session could not be confined to its "
                     f"copy ({type(exc).__name__}: {exc}); its harness was not started\n")
    sys.stderr.flush()
    os._exit(126)


def main(args) -> None:
    """The launcher: ``<spec file> <argv...>``. Isolates, forks the namespace's first
    process, which mounts its own ``/proc``, applies Landlock and the seccomp filter
    and starts the harness; each level passes signals down and the exit code up."""
    try:
        descriptor = os.open(args[0], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(descriptor, encoding="utf-8") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ValueError("the spec is not a regular file")
            spec = json.load(handle)
        target = list(args[1:])
        if (not target or not isinstance(spec, dict) or not valid_spec(spec, spec.get("holder"))
                or args[0] != spec_path(spec["holder"])):
            raise ValueError("no command" if not target else "an invalid confinement")
        with contextlib.suppress(OSError):
            os.unlink(args[0])  # one launch, one spec: nothing is left in copies/
        cwd = os.getcwd()
        isolate(spec)
    except Exception as exc:  # noqa: BLE001 - never start the harness unconfined
        _refuse(exc)
    first = os.fork()
    if first:
        _forward(first)
        os._exit(_wait(first))
    try:
        libc = _libc()
        _check(libc.prctl(ctypes.c_int(_PR_SET_PDEATHSIG), ctypes.c_ulong(signal.SIGKILL),
                          ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)), "pdeathsig")
        _mount(libc, "proc", "/proc", "proc", _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
        os.chdir(cwd)  # through the new mounts: the holder's writable copy
        for name in SERVICE_VARIABLES:
            os.environ.pop(name, None)
        for name in ("TMPDIR", "TMP", "TEMP"):
            os.environ[name] = spec["tmp"]
        os.environ.update(REFRESH_OVERRIDES)
        apply(spec)
        refuse_unix_sockets()
    except Exception as exc:  # noqa: BLE001
        _refuse(exc)
    harness = os.fork()
    if harness:
        _forward(harness)
        os._exit(_wait(harness))
    try:
        os.execvp(target[0], target)
    except OSError as exc:
        sys.stderr.write(f"garuda: cannot start {target[0]}: {exc}\n")
        sys.stderr.flush()
        os._exit(127)


def _probe() -> None:
    """The child :func:`namespace_problem` runs: the namespaces, every mount read-only,
    a tmpfs, and a ``/proc`` of a new PID namespace; prints ``ok``."""
    try:
        libc = _libc()
        _enter_namespaces(libc)
        _all_read_only(libc)
        _mount(libc, "tmpfs", "/tmp", "tmpfs", _MS_NOSUID | _MS_NODEV, "size=16k")
        _remount_read_only(libc, "/tmp")
        child = os.fork()
        if child == 0:
            try:
                _mount(libc, "proc", "/proc", "proc", _MS_NOSUID | _MS_NODEV | _MS_NOEXEC)
                os._exit(0 if os.getpid() == 1 else 3)
            except BaseException:  # noqa: BLE001
                os._exit(4)
        code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
        if code != 0:
            raise OSError(f"a new PID namespace cannot mount its /proc (exit {code})")
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
        sys.exit(1)
    print("ok")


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
    it), through descriptors and without following a symlink, however deep; never
    raises."""
    try:
        top = _open_thawed(os.fspath(path), None)
    except OSError:
        return
    try:
        _thaw_walk(top, remove=False)
    except OSError:
        pass
    finally:
        os.close(top)


def _too_large(what: str) -> OSError:
    return OSError(_errno.EFBIG, f"copy.too_large: {what}")


def copy_digest(path: str | os.PathLike, *, limits: snap.Limits = snap.DEFAULT_LIMITS) -> str:
    """A digest of everything beneath ``path``: each entry's relative name, type, mode
    and content (a file's bytes, a symlink's target), in name order.

    The capture's snapshot limits apply here too: a tree with more entries, a larger
    file or more total bytes than ``limits`` raises ``OSError`` (EFBIG), judged from
    ``lstat`` sizes before any byte of the offending file is read."""
    root = os.fspath(path)
    digest = hashlib.sha256()
    info = os.lstat(root)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError(root)
    entries = 0
    total = 0
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        dirs.sort()
        relative = os.path.relpath(current, root)
        digest.update(json.dumps(["d", relative, stat.S_IMODE(os.lstat(current).st_mode)])
                      .encode("utf-8", "surrogateescape") + b"\n")
        for name in sorted(files + [d for d in dirs if os.path.islink(os.path.join(current, d))]):
            entries += 1
            if entries > limits.max_files:
                raise _too_large(f"more than {limits.max_files} files")
            entry = os.path.join(current, name)
            info = os.lstat(entry)
            name_in = os.path.join(relative, name)
            if stat.S_ISLNK(info.st_mode):
                record = ["l", name_in, os.readlink(entry)]
            elif stat.S_ISREG(info.st_mode):
                if info.st_size > limits.max_file_bytes:
                    raise _too_large(f"{name_in} is over {limits.max_file_bytes} bytes")
                total += info.st_size
                if total > limits.max_total_bytes:
                    raise _too_large(f"more than {limits.max_total_bytes} bytes in total")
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
