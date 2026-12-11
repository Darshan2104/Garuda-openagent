"""Keep the machine awake while a flow runs (``flows.keep_awake``, #1050).

A best-effort sleep inhibitor, never a guarantee: when the global
``settings.yaml`` sets ``flows.keep_awake: true``, :func:`hold` starts one
inhibitor process tied to this process's pid for as long as any flow (or a
usage-limit wait) is active here:

- macOS: ``caffeinate -i -w PID``, which also ends by itself when PID dies;
- Linux: ``systemd-inhibit`` around a shell loop that ends when PID dies.

The hold is reference-counted per process (a dashboard or SDK host may run
several flows at once) and released on every exit path of the ``with`` block,
including cancellation by SIGTERM. A hard kill of Garuda is covered by the
inhibitor's own watch of the pid. A missing tool prints one info line per
process and never fails the flow. With the setting off or absent nothing here
looks up or starts anything.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator, Mapping
from typing import Any

SETTINGS_KEY = "flows"
#: Keys the global ``flows`` entry may hold; ``branching`` is validated by
#: :mod:`garuda.flows.branching` (#1054).
_KEYS = frozenset({"keep_awake", "branching"})
#: Seconds between the Linux watcher's checks that the flow process is alive.
_WATCH_INTERVAL = 5
#: Seconds release waits for the inhibitor to exit on SIGTERM before SIGKILL;
#: kept short because release runs on the event loop of a host running flows.
_RELEASE_WAIT = 0.5

_lock = threading.Lock()
_depth = 0
_proc: subprocess.Popen | None = None
_warned: set[str] = set()


def parse_settings(value: object) -> bool:
    """``flows.keep_awake`` from the ``flows`` value of the global settings.

    Absent means off. A non-mapping ``flows``, an unknown key under it, or a
    non-boolean ``keep_awake`` raises ``ValueError``.
    """
    if value is None:
        return False
    if not isinstance(value, Mapping):
        raise ValueError("flows must be a mapping")
    unknown = sorted(str(k) for k in value if k not in _KEYS)
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; use branching, keep_awake")
    flag = value.get("keep_awake", False)
    if not isinstance(flag, bool):
        raise ValueError("keep_awake must be true or false")
    return flag


def enabled(settings: Mapping[str, Any] | None = None) -> bool:
    """Whether the global settings turn the hold on; an unreadable or invalid
    setting means off (``garuda doctor`` reports it as ``settings.invalid``)."""
    try:
        if settings is None:
            settings = _read_global_settings()
        return parse_settings(settings.get(SETTINGS_KEY))
    except Exception:
        return False


def _read_global_settings() -> Mapping[str, Any]:
    """The global ``settings.yaml`` as a mapping (``{}`` when absent); raises on
    an unreadable or non-mapping file, which :func:`enabled` treats as off."""
    from pathlib import Path

    import yaml

    from garuda.config.agent_home import global_settings_path
    from garuda.config_sources import read_source_text, source_is_file

    path = Path(global_settings_path())
    if not source_is_file(path):
        return {}
    data = yaml.safe_load(read_source_text(path)) or {}
    if not isinstance(data, Mapping):
        raise ValueError(f"{path} must be a mapping")
    return data


def tool() -> str | None:
    """The inhibitor this platform would use, if it is on PATH."""
    if sys.platform == "darwin":
        name = "caffeinate"
    elif sys.platform.startswith("linux"):
        name = "systemd-inhibit"
    else:
        return None
    return name if shutil.which(name) else None


def command(pid: int) -> list[str] | None:
    """The inhibitor command tied to ``pid``, or ``None`` when none is available."""
    name = tool()
    if name == "caffeinate":
        return [name, "-i", "-w", str(pid)]
    if name == "systemd-inhibit":
        watch = f'while kill -0 "$1" 2>/dev/null; do sleep {_WATCH_INTERVAL}; done'
        return [name, "--what=idle:sleep", "--who=garuda", "--why=garuda flow running",
                "--mode=block", "sh", "-c", watch, "sh", str(pid)]
    return None


def _info(message: str, kind: str = "start") -> None:
    """One info line per kind per process, on stderr (never stdout ``--json``)."""
    if kind in _warned:
        return
    _warned.add(kind)
    try:
        print(f"garuda: {message}", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


def _start() -> subprocess.Popen | None:
    argv = command(os.getpid())
    if argv is None:
        _info("flows.keep_awake is on but no sleep inhibitor (caffeinate or systemd-inhibit) "
              "was found; the machine may sleep during the flow")
        return None
    try:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        _info(f"flows.keep_awake: could not start {argv[0]} ({exc}); the machine may sleep "
              "during the flow")
        return None


def _stop(proc: subprocess.Popen) -> None:
    # Its own session: signal the group so the Linux watcher shell ends too.
    def _signal(sig) -> None:
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            with contextlib.suppress(OSError):
                proc.send_signal(sig)

    if proc.poll() is None:
        _signal(signal.SIGTERM)
    try:
        proc.wait(timeout=_RELEASE_WAIT)
    except subprocess.TimeoutExpired:
        # SIGKILL cannot be ignored; reap it off the event loop.
        _signal(signal.SIGKILL)
        threading.Thread(target=proc.wait, name="keep-awake-reap", daemon=True).start()


@contextlib.contextmanager
def hold() -> Iterator[None]:
    """Hold the inhibitor for the ``with`` block when ``flows.keep_awake`` is on."""
    global _depth, _proc
    if not enabled():
        yield
        return
    with _lock:
        _depth += 1
        if _depth == 1:
            _proc = _start()
        elif _proc is not None and _proc.poll() is not None:
            # Ended early (refused by polkit, killed from outside): say so once
            # and start a fresh one for this flow instead of keeping a dead one.
            _info(f"flows.keep_awake: the sleep inhibitor exited early (status "
                  f"{_proc.returncode}); starting it again", kind="early-exit")
            _proc = _start()
    try:
        yield
    finally:
        with _lock:
            _depth -= 1
            proc = _proc if _depth == 0 else None
            if _depth == 0:
                _proc = None
        if proc is not None:
            _stop(proc)
