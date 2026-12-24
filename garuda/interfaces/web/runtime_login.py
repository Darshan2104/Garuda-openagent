"""Log in to a harness from the dashboard by running its own documented login command.

The Runtimes page's **Log in** (and, where the vendor documents one, **Log out**) button
runs exactly the manifest's ``login.argv`` / ``login.logout_argv`` — the command the
user would otherwise type, e.g. ``claude auth login`` — under a pseudo-terminal owned
by this dashboard process, and streams what it prints to the browser. Nothing else:

* **No credential is ever touched.** Garuda does not read, write, copy or parse a
  credential file or token; the vendor command stores whatever it stores, where it
  stores it. Success is decided by the manifest's existing login probe, re-run after the
  command exits (``acp.login_probe``), never by reading what was written.
* **The command is the manifest's.** The argv comes only from the trusted manifest
  (built-in or the user's global settings). The browser names a runtime id and nothing
  else; what the user types is written to the command's terminal as input, never placed
  on a command line, and no shell is involved.
* **What streams is redacted.** The transcript lives in memory only, bounded, and every
  read of it is passed through :func:`garuda.context.redact.redact_text`; what the user
  typed (a pasted authorization code) is masked in the echo. Only "started" and
  "finished with exit code N" reach the server log — never the output.
* **It cannot outlive its user.** One login per runtime at a time; the whole process
  group is killed on Cancel, when the page stops polling (closed tab, navigation), on a
  timeout (10 minutes) and when the dashboard stops.

Authority is the dashboard's own: the routes in ``routes.py`` require write mode and the
request gate (loopback Host, same-origin Origin, the capability token), exactly like every
other mutating dashboard action.
"""

from __future__ import annotations

import codecs
import logging
import os
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

try:  # POSIX terminals only; elsewhere a start is refused with a reason
    import fcntl
    import termios
except ImportError:  # pragma: no cover - Windows
    fcntl = termios = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

#: How long one login may run before it is killed.
LOGIN_TIMEOUT_SECONDS = 600.0
#: A running login whose page has not polled for this long is killed: the tab closed or
#: navigated away without saying so. Generous, because a browser throttles a hidden tab's
#: timers (to once a minute in Chrome) while the user completes the vendor's sign-in.
HEARTBEAT_GRACE_SECONDS = 150.0
#: A finished login's transcript is dropped this long after it ended.
RETAIN_SECONDS = 900.0
#: Logins running at once across every runtime.
MAX_CONCURRENT = 4
#: Bytes of decoded output kept per login (its tail); a login prints a few lines.
MAX_TRANSCRIPT_CHARS = 64 * 1024
#: The longest line a user may send to the command, in UTF-8 bytes: a terminal's line
#: discipline holds 4095 bytes of a line, and anything longer is refused, never truncated.
MAX_INPUT_BYTES = 4095
#: How long one input may wait for the command's terminal to take it before it is refused.
INPUT_WRITE_SECONDS = 1.0
#: Wide enough that a vendor CLI never wraps its sign-in URL across lines.
PTY_COLUMNS, PTY_ROWS = 1000, 50
TERMINATE_GRACE_SECONDS = 3.0

RUNNING, CHECKING = "running", "checking"
SUCCEEDED, FAILED, CANCELLED, TIMED_OUT = "succeeded", "failed", "cancelled", "timed_out"
ACTIONS = ("login", "logout")


class LoginRefused(Exception):
    """A start or input the manager will not perform; ``code`` and ``status`` for HTTP."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def command_for(manifest, action: str) -> tuple[str, ...] | None:
    """The manifest's documented command for ``action``, or ``None`` when it has none."""
    login = getattr(manifest, "login", None)
    if login is None:
        return None
    argv = login.argv if action == "login" else login.logout_argv
    return tuple(argv) if argv else None


def command_text(argv: tuple[str, ...] | None) -> str | None:
    return shlex.join(argv) if argv else None


# --- terminal output to text ---------------------------------------------------------

#: One terminal token: an OSC string (dropped; an OSC 8 link's visible text stays), a CSI
#: sequence (``ESC [ params final``), another escape, or one character.
_TOKEN = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?"
                    r"|\x1b\[([0-?]*)[ -/]*([@-~])"
                    r"|\x1b[()*+][0-9A-Za-z]|\x1b[@-Z\\-_=>78]?"
                    r"|.", re.S)
_URL = re.compile(r"https?://[^\s<>\"'`\x00-\x1f]+")
_URL_TRAIL = ".,;:!?)]}'\""
#: A device / one-time code: groups of capitals and digits joined by dashes, on a line
#: that says "code" (``ABCD-EFGH``, ``WDJB-MJHT``, ``1A2B-3C4D5``).
_DEVICE_CODE = re.compile(r"\b[A-Z0-9]{4,10}(?:-[A-Z0-9]{3,10})+\b")
#: The command's last line reads as a question for the user.
_PROMPT = re.compile(r"(?i)(?:[:>?]\s*$|\bpaste\b|\benter\b|\bpress\b|\btype\b)")


def _number(params: str, default: int = 1) -> int:
    """A CSI parameter, bounded: a move larger than the screen is clamped to it anyway."""
    head = params.split(";", 1)[0]
    if not head.isdigit():
        return default
    value = 10 ** 7 if len(head) > 7 else int(head)  # never parse a huge int from output
    return value if value > 0 else default


def terminal_text(raw: str) -> str:
    """What a terminal would show for ``raw``, as plain text.

    A small screen model, enough for a vendor login's output: a carriage return moves to
    the line's start and what follows overwrites it, a backspace moves left, cursor
    up/down/column moves and line/screen erases are applied (an interactive CLI redraws
    its prompt with them), and every other escape sequence is dropped."""
    rows: list[list[str]] = [[]]
    r = c = 0
    last_col = PTY_COLUMNS - 1

    def bottom() -> int:
        # The screen is the last PTY_ROWS rows; the cursor cannot leave it downwards.
        return max(len(rows) - 1, max(0, len(rows) - PTY_ROWS) + PTY_ROWS - 1)

    def put(ch: str) -> None:
        nonlocal c
        row = rows[r]
        if c > len(row):
            row.extend(" " * (c - len(row)))
        if c == len(row):
            row.append(ch)
        else:
            row[c] = ch
        c += 1

    for token in _TOKEN.finditer(raw):
        text, params, final = token.group(0), token.group(1), token.group(2)
        if final is not None:
            n = _number(params)
            if final == "A":
                r = max(0, r - n)
            elif final == "B":
                r = min(r + n, bottom())
            elif final == "C":
                c = min(c + n, last_col)
            elif final == "D":
                c = max(0, c - n)
            elif final == "G":
                c = min(n, PTY_COLUMNS) - 1
            elif final in "Hf":
                parts = (params.split(";") + ["", ""])[:2]
                top = max(0, len(rows) - PTY_ROWS)
                r = top + min(_number(parts[0]), PTY_ROWS) - 1
                c = min(_number(parts[1]), PTY_COLUMNS) - 1
            elif final == "K":
                mode = _number(params, 0) if params else 0
                rows[r] = [] if mode == 2 else ([" "] * c + rows[r][c:] if mode == 1 else rows[r][:c])
            elif final == "J":
                mode = _number(params, 0) if params else 0
                if mode == 0:
                    rows[r] = rows[r][:c]
                    del rows[r + 1:]
            while len(rows) <= r:
                rows.append([])
            continue
        if text.startswith("\x1b"):
            continue
        if text == "\r":
            c = 0
        elif text == "\n":
            r += 1
            c = 0
            while len(rows) <= r:
                rows.append([])
        elif text == "\b":
            c = max(0, c - 1)
        elif text == "\t":
            for _ in range(8 - c % 8):
                put(" ")
            c = min(c, last_col)
        elif text >= " " and text != "\x7f":
            put(text)
            c = min(c, last_col)  # a full line overwrites its last column, as a terminal does
    return "\n".join("".join(row).rstrip() for row in rows)


def links_in(text: str) -> list[str]:
    """Every http(s) URL in ``text``, once each, in order."""
    found: list[str] = []
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(_URL_TRAIL)
        if url not in found:
            found.append(url)
    return found


def codes_in(text: str) -> list[str]:
    """Device or one-time codes printed on a line that mentions a code."""
    found: list[str] = []
    for line in text.splitlines():
        if "code" not in line.lower():
            continue
        bare = _URL.sub(" ", line)
        for match in _DEVICE_CODE.finditer(bare):
            value = match.group(0)
            if any(c.isalpha() for c in value) and value not in found:
                found.append(value)
    return found


# --- one login -------------------------------------------------------------------------


@dataclass
class LoginSession:
    login_id: str
    runtime_id: str
    action: str
    argv: tuple[str, ...]
    process: subprocess.Popen
    master_fd: int
    started_at: float
    deadline_at: float
    last_seen: float
    state: str = RUNNING
    exit_code: int | None = None
    error: str | None = None
    login_check: dict | None = None
    finished_at: float | None = None
    last_output_at: float = 0.0
    stop_reason: str | None = None
    #: What the user typed, kept only to mask its echo in the transcript.
    typed: list[str] = field(default_factory=list)
    raw: str = ""
    version: int = 0
    #: Set, under ``lock``, before the master fd is closed: no write may use a reused fd.
    fd_closed: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    _visible_cache: tuple[int, int, str] | None = None

    @property
    def done(self) -> bool:
        return self.state not in (RUNNING, CHECKING)

    def _visible(self) -> str:
        """The redacted screen text; computed once per output change, not once per poll."""
        from garuda.context.redact import redact_text

        key = (self.version, len(self.typed))
        if self._visible_cache is not None and self._visible_cache[:2] == key:
            return self._visible_cache[2]
        text = terminal_text(self.raw)
        for value in sorted(self.typed, key=len, reverse=True):
            text = text.replace(value, "•" * 8)
        text = redact_text(text)[0]
        self._visible_cache = (*key, text)
        return text

    def awaiting_input(self, now: float) -> bool:
        """The command is running, quiet, and its last line reads as a question. Caller
        holds ``lock``."""
        if self.state != RUNNING or self.fd_closed or now - self.last_output_at < 0.3:
            return False
        output = self._visible()
        last_line = next((line for line in reversed(output.splitlines()) if line.strip()), "")
        return bool(last_line) and bool(_PROMPT.search(last_line))

    def snapshot(self, now: float) -> dict[str, Any]:
        with self.lock:
            output = self._visible()
            state = self.state
            awaiting = self.awaiting_input(now)
            return {
                "login_id": self.login_id,
                "runtime_id": self.runtime_id,
                "action": self.action,
                "command": command_text(self.argv),
                "state": state,
                "done": self.done,
                "started_at": self.started_at,
                "deadline_at": self.deadline_at,
                "finished_at": self.finished_at,
                "exit_code": self.exit_code,
                "error": self.error,
                "login_check": self.login_check,
                "output": output[-MAX_TRANSCRIPT_CHARS:],
                "links": links_in(output),
                "codes": codes_in(output),
                "awaiting_input": awaiting,
                "version": self.version,
            }


def _pty_env() -> dict[str, str]:
    """The probes' minimal environment (PATH, HOME, USER, LANG) plus a plain terminal.

    Nothing from the dashboard's own environment reaches the command — not its token,
    not a provider key — so the vendor CLI logs in with its default configuration."""
    from garuda.acp.catalog import _minimal_env

    env = _minimal_env()
    env.update({"TERM": "dumb", "NO_COLOR": "1", "COLUMNS": str(PTY_COLUMNS),
                "LINES": str(PTY_ROWS)})
    return env


#: Run in the child (a fresh session): take stdin as the controlling terminal, then exec
#: argv[1:] as given. No shell, no PATH lookup: argv[1] is the absolute path checked.
_CTTY_EXEC = ("import fcntl, os, sys, termios\n"
              "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
              "os.execv(sys.argv[1], sys.argv[1:])\n")


def _kill_group(process: subprocess.Popen, grace: float = TERMINATE_GRACE_SECONDS) -> None:
    """SIGTERM the command's whole process group, then SIGKILL what is left."""
    pgid = process.pid  # start_new_session: the command leads its own group
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, grace)):
        try:
            os.killpg(pgid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
        if sig is signal.SIGTERM:
            # The leader is gone; anything it left in the group goes too.
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        return


class LoginManager:
    """Every login this dashboard runs. Thread-safe; owned by the dashboard context."""

    def __init__(self, *, timeout: float = LOGIN_TIMEOUT_SECONDS,
                 heartbeat_grace: float = HEARTBEAT_GRACE_SECONDS,
                 max_concurrent: int = MAX_CONCURRENT,
                 probe_run: Callable | None = None,
                 on_finish: Callable[[str], None] | None = None):
        self.timeout = timeout
        self.heartbeat_grace = heartbeat_grace
        self.max_concurrent = max_concurrent
        self.probe_run = probe_run
        self.on_finish = on_finish
        self._sessions: dict[str, LoginSession] = {}
        self._lock = threading.Lock()
        self._closed = False
        self._reaper: threading.Thread | None = None
        self._stop = threading.Event()

    # -- lifecycle -------------------------------------------------------------------

    def _ensure_reaper(self) -> None:
        if self._reaper is None or not self._reaper.is_alive():
            self._reaper = threading.Thread(target=self._reap_loop, name="garuda-web-login-reaper",
                                            daemon=True)
            self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop.wait(0.5):
            self.reap()

    def reap(self, now: float | None = None) -> None:
        """Kill a login past its deadline or whose page stopped polling; drop old ones."""
        moment = time.time() if now is None else now
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            if session.state == RUNNING:
                if moment >= session.deadline_at:
                    self._stop_session(session, TIMED_OUT,
                                       f"stopped after {self.timeout:g}s without finishing")
                elif moment - session.last_seen >= self.heartbeat_grace:
                    self._stop_session(session, CANCELLED, "stopped: the page stopped watching it")
            elif session.done and session.finished_at is not None \
                    and moment - session.finished_at >= RETAIN_SECONDS:
                with self._lock:
                    if self._sessions.get(session.runtime_id) is session:
                        del self._sessions[session.runtime_id]

    def close(self) -> None:
        """Kill every running login; the dashboard is stopping."""
        self._closed = True
        self._stop.set()
        with self._lock:
            sessions = list(self._sessions.values())
        for session in sessions:
            if session.state == RUNNING:
                self._stop_session(session, CANCELLED, "stopped: the dashboard stopped")

    # -- operations ------------------------------------------------------------------

    def start(self, manifest, action: str = "login") -> dict[str, Any]:
        if action not in ACTIONS:
            raise LoginRefused("invalid_request", "`action` must be login or logout.", 400)
        argv = command_for(manifest, action)
        if argv is None:
            instructions = getattr(getattr(manifest, "login", None), "instructions", "") or ""
            raise LoginRefused(
                "no_login_command",
                f"{manifest.runtime_id} documents no {action} command"
                + (f"; {instructions}" if instructions else "."), 400)
        if self._closed:
            raise LoginRefused("unavailable", "The dashboard is stopping.", 503)
        if fcntl is None or termios is None:
            raise LoginRefused("unavailable", "Logging in from the dashboard needs a POSIX "
                               "terminal; run the command yourself: " + command_text(argv), 503)
        executable = shutil.which(argv[0], path=_pty_env().get("PATH"))
        if executable is None:
            raise LoginRefused("login_unavailable",
                               f"{argv[0]} is not on this dashboard's PATH; install it first.")
        with self._lock:
            current = self._sessions.get(manifest.runtime_id)
            if current is not None and not current.done:
                raise LoginRefused("login_in_progress",
                                   f"A {current.action} for {manifest.runtime_id} is already "
                                   "running; finish or cancel it first.")
            running = sum(1 for s in self._sessions.values() if not s.done)
            if running >= self.max_concurrent:
                raise LoginRefused("too_many_logins",
                                   f"{running} logins are already running; finish one first.")
            session = self._spawn(manifest, action, argv, executable)
            self._sessions[manifest.runtime_id] = session
        self._ensure_reaper()
        logger.info("Dashboard %s started for runtime %s (%s)", action, manifest.runtime_id,
                    command_text(argv))
        threading.Thread(target=self._pump, args=(session, manifest),
                         name=f"garuda-web-login-{manifest.runtime_id}", daemon=True).start()
        return session.snapshot(time.time())

    def _spawn(self, manifest, action, argv, executable) -> LoginSession:
        master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", PTY_ROWS, PTY_COLUMNS, 0, 0))
            # Never block a request thread on a command that stops reading its terminal.
            os.set_blocking(master, False)
            # The terminal becomes the command's controlling terminal (a CLI that opens
            # /dev/tty for its prompt needs one), as pty.fork does: after setsid, a
            # TIOCSCTTY in the child, then exec of exactly the resolved executable.
            process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _CTTY_EXEC, executable, *argv[1:]],
                stdin=slave, stdout=slave, stderr=slave,
                env=_pty_env(), cwd=os.path.expanduser("~") or "/",
                start_new_session=True, close_fds=True,
            )
        except OSError as exc:
            os.close(master)
            raise LoginRefused("login_unavailable", f"could not start {argv[0]}: {exc}") from None
        finally:
            os.close(slave)
        now = time.time()
        return LoginSession(
            login_id=uuid.uuid4().hex, runtime_id=manifest.runtime_id, action=action,
            argv=argv, process=process, master_fd=master, started_at=now,
            deadline_at=now + self.timeout, last_seen=now, last_output_at=now)

    def _pump(self, session: LoginSession, manifest) -> None:
        """Read the terminal until the command exits, then re-run the login probe.

        Whatever goes wrong in here, the login ends: its process group is killed, its
        terminal closed and it is marked done, so a fault can never hold the runtime's
        one login slot."""
        try:
            self._pump_inner(session, manifest)
        except Exception:  # noqa: BLE001 - reported on the login, never left running
            logger.exception("Dashboard %s for runtime %s failed", session.action,
                             session.runtime_id)
        finally:
            if session.process.poll() is None:
                _kill_group(session.process)
            self._close_terminal(session)
            with session.lock:
                if not session.done:
                    session.state = FAILED
                    session.error = session.error or "the dashboard failed while running the login"
                if session.finished_at is None:
                    session.finished_at = time.time()
                session.version += 1

    @staticmethod
    def _close_terminal(session: LoginSession) -> None:
        with session.lock:
            if session.fd_closed:
                return
            session.fd_closed = True
            try:
                os.close(session.master_fd)
            except OSError:
                pass

    def _pump_inner(self, session: LoginSession, manifest) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = session.master_fd
        exited_at: float | None = None
        while True:
            try:
                ready, _, _ = select.select([fd], [], [], 0.2)
            except (OSError, ValueError):
                break
            if ready:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    break
                with session.lock:
                    session.raw = (session.raw + decoder.decode(chunk))[-4 * MAX_TRANSCRIPT_CHARS:]
                    session.last_output_at = time.time()
                    session.version += 1
                continue
            if session.process.poll() is not None:
                # Exited and quiet. A child it left holding the terminal is killed below.
                exited_at = exited_at or time.time()
                if time.time() - exited_at >= 0.3:
                    break
        try:
            code = session.process.wait(timeout=TERMINATE_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _kill_group(session.process)
            code = session.process.poll()
        try:  # leave nothing of its group behind
            os.killpg(session.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        self._close_terminal(session)
        with session.lock:
            session.exit_code = code
            stopped = session.state in (CANCELLED, TIMED_OUT)
            if not stopped:
                session.state = CHECKING
            session.version += 1
        check = self._recheck(manifest)
        with session.lock:
            session.login_check = check
            if not stopped:
                session.state, session.error = self._verdict(session, code, check)
            session.finished_at = time.time()
            session.version += 1
        logger.info("Dashboard %s for runtime %s finished: %s (exit code %s)", session.action,
                    session.runtime_id, session.state, code)
        if self.on_finish is not None:
            try:
                self.on_finish(session.runtime_id)
            except Exception:  # noqa: BLE001 - a stale cache is not the login's failure
                logger.debug("login on_finish hook failed", exc_info=True)

    def _recheck(self, manifest) -> dict:
        """The runtime's existing login probe, run now (the Refresh login checks path)."""
        from garuda.acp import login_refresh
        from garuda.acp.login_probe import probe_login
        from garuda.interfaces.web.providers import login_readings

        try:
            if manifest.auth_probe is not None:
                login_refresh.forget(manifest.auth_probe.argv)  # it may have just changed
            probe_login(manifest, cache_ttl=0, run=self.probe_run)
        except Exception:  # noqa: BLE001 - the reading below says "not checked"
            logger.warning("Login probe for %s failed after login", manifest.runtime_id,
                           exc_info=True)
        return login_readings([manifest]).get(manifest.runtime_id) or {"state": "not_checked"}

    @staticmethod
    def _verdict(session: LoginSession, code: int | None, check: dict) -> tuple[str, str | None]:
        state = check.get("state")
        wanted = "authenticated" if session.action == "login" else "logged_out"
        if code == 0 and state in (wanted, "no_probe"):
            return SUCCEEDED, None
        if code != 0:
            output = session._visible()
            last = next((line.strip() for line in reversed(output.splitlines()) if line.strip()), "")
            detail = f": {last[:300]}" if last else ""
            return FAILED, f"{command_text(session.argv)} exited with code {code}{detail}"
        return FAILED, (f"{command_text(session.argv)} finished, but the login check reads "
                        f"{str(state).replace('_', ' ')}")

    def _stop_session(self, session: LoginSession, state: str, reason: str) -> None:
        with session.lock:
            if session.state != RUNNING:
                return
            session.state = state
            session.error = reason
            session.version += 1
        logger.info("Dashboard %s for runtime %s %s", session.action, session.runtime_id, reason)
        _kill_group(session.process)

    def _find(self, runtime_id: str, login_id: str | None) -> LoginSession:
        with self._lock:
            session = self._sessions.get(runtime_id)
        if session is None or (login_id is not None and session.login_id != login_id):
            raise LoginRefused("not_found", f"No login for {runtime_id!r} with that id.", 404)
        return session

    def status(self, runtime_id: str, login_id: str | None = None) -> dict[str, Any]:
        """The login's state and redacted transcript; reading it is the page's heartbeat."""
        session = self._find(runtime_id, login_id)
        now = time.time()
        session.last_seen = now
        return session.snapshot(now)

    def send_input(self, runtime_id: str, login_id: str, text: str) -> dict[str, Any]:
        session = self._find(runtime_id, login_id)
        if not isinstance(text, str):
            raise LoginRefused("invalid_request", "`text` must be a string.", 400)
        if any(ord(c) < 32 or ord(c) == 127 for c in text):
            raise LoginRefused("invalid_request", "`text` must be one line of printable text.", 400)
        data = text.encode("utf-8")
        if len(data) > MAX_INPUT_BYTES:
            raise LoginRefused("invalid_request",
                               f"`text` must be at most {MAX_INPUT_BYTES} bytes; it is "
                               f"{len(data)}.", 400)
        # A carriage return is Enter for a raw-mode prompt and, through the terminal's ICRNL,
        # a newline for a line-mode one.
        data += b"\r"
        with session.lock:  # the fd cannot be closed (and reused) while this writes
            if session.state != RUNNING or session.fd_closed:
                raise LoginRefused("login_finished", "This login is no longer running.")
            if not session.awaiting_input(time.time()):
                raise LoginRefused("not_awaiting_input",
                                   "The login command is not asking for input right now.")
            if len(text) >= 4:
                session.typed.append(text)
            session.last_seen = time.time()
            sent = 0
            deadline = time.monotonic() + INPUT_WRITE_SECONDS
            while sent < len(data):
                try:
                    sent += os.write(session.master_fd, data[sent:])
                    continue
                except BlockingIOError:
                    pass
                except OSError as exc:
                    raise LoginRefused("login_finished", f"The login command is gone: {exc}") from None
                left = deadline - time.monotonic()
                if left <= 0:
                    raise LoginRefused("input_not_read",
                                       "The login command is not reading its input; cancel it "
                                       "and try again." + (" Part of the line was sent." if sent else ""))
                select.select([], [session.master_fd], [], min(left, 0.1))
        return session.snapshot(time.time())

    def cancel(self, runtime_id: str, login_id: str) -> dict[str, Any]:
        session = self._find(runtime_id, login_id)
        self._stop_session(session, CANCELLED, "cancelled from the dashboard")
        return session.snapshot(time.time())

    def wait(self, runtime_id: str, timeout: float = 10.0) -> dict[str, Any]:
        """Block until the runtime's login is done (tests and the shutdown path)."""
        deadline = time.time() + timeout
        session = self._find(runtime_id, None)
        while not session.done or session.finished_at is None:
            if time.time() >= deadline:
                break
            time.sleep(0.05)
        return session.snapshot(time.time())
