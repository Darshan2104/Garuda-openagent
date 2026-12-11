"""What the agent changed, and putting back what it should not have left running.

An agent is judged on the state of the workspace after it stops, not on the
state during the run. A background server started for a quick test is invisible
in the transcript and fatal in the result: whoever inspects the box next finds
the port taken and the process alive.

The ledger records mutations as they happen and sweeps agent-started processes
before the completion gate runs — so verification observes the same workspace an
outside observer would, rather than one propped up by processes about to vanish.
"""

import asyncio
import logging
import os
import re
import shlex
import signal
import subprocess
from dataclasses import dataclass, field
from typing import Any

from garuda.core.permissions import WRITE_TOOLS
from garuda.core.shell_syntax import scan_shell
from garuda.types import ToolCall, ToolResult

logger = logging.getLogger(__name__)

# Tools whose successful execution mutates the workspace.
_WRITE_TOOLS = frozenset(WRITE_TOOLS)

# A command is backgrounded by a single `&` control operator anywhere in it
# (`a &`, `a & b`, `(a &)`, `a &\nb`; see `_background_operators`), or by a
# launcher that detaches. Launchers count only as the command word of a shell
# segment (see `_detaches`): `nohup x` launches, `cat nohup.out` does not.
_DETACHERS = frozenset({"nohup", "setsid", "disown"})

# Long-running servers are frequently started without any backgrounding marker,
# via a launcher that daemonises itself. Recognised so they are swept too, along
# with `systemctl start x` and `service x start`.
_DAEMONISERS = frozenset(
    {"nginx", "httpd", "apache2", "redis-server", "mongod", "mysqld", "postgres", "dockerd"}
)

# Commands used to inspect listeners, in preference order.
_LISTENER_PROBES = (
    "ss -ltnp 2>/dev/null",
    "netstat -ltnp 2>/dev/null",
    "lsof -nP -iTCP -sTCP:LISTEN 2>/dev/null",
)

MAX_SWEEP_TARGETS = 24

# Where a backgrounding command records the process group it leaves behind.
# Everything it started is in that group, which makes it a precise handle rather
# than a guess reconstructed from the command text.
#
# A file, not stdout, for two reasons. A launch that does *not* redirect its
# output holds the shell's pipe open, so output it writes after the drain bound
# is never captured — and that is exactly the launch that most needs sweeping.
# And keeping the marker off stdout means the model's view of the command output
# is byte-for-byte what the command produced. Under /tmp, like background task
# logs, so it never shows up in a `git diff` of the workspace.
LAUNCH_DIR = "/tmp/garuda-launch"

# Self-contained so it still works inside docker/remote where the Garuda package
# may not be installed. ``os.kill(-pid, sig)`` is the portable process-group
# form; dash's builtin ``kill -$pid`` is not.
# Collect descendants *before* signalling. Killing a parent first reparents its
# children to init and clears ``pgrep -P``, which is exactly how Ubuntu CI left
# ``sleep`` / ``server.py`` orphans after a "successful" group kill.
_KILL_TREE_PY = """
import os, signal, subprocess, sys
sig = getattr(signal, "SIG" + sys.argv[1])
roots, seen, ordered = [], set(), []

def collect(pid):
    if pid in seen or pid <= 1:
        return
    seen.add(pid)
    for flag in ("-P", "-g"):
        try:
            out = subprocess.check_output(
                ["pgrep", flag, str(pid)], text=True, stderr=subprocess.DEVNULL
            )
        except Exception:
            out = ""
        for raw in out.split():
            try:
                collect(int(raw))
            except ValueError:
                pass
    ordered.append(pid)

for raw in sys.argv[2:]:
    try:
        roots.append(int(raw))
    except ValueError:
        pass
for root in roots:
    collect(root)
for pid in ordered:
    for target in (-pid, pid):
        try:
            os.kill(target, sig)
        except OSError:
            pass
"""


def apply_kill_tree(signal_name: str, *pids: str) -> None:
    """Signal pids from this process. Used on LocalEnvironment so quoting cannot drop the kill.

    Walks children/group mates first, then signals leaves-before-roots. Signalling
    a parent before collecting orphans the grandchildren under init — the Ubuntu
    pinned-CI failure mode for background reaping.
    """
    sig = getattr(signal, "SIG" + signal_name)
    seen: set[int] = set()
    ordered: list[int] = []

    def collect(pid: int) -> None:
        if pid in seen or pid <= 1:
            return
        seen.add(pid)
        for flag in ("-P", "-g"):
            try:
                out = subprocess.check_output(
                    ["pgrep", flag, str(pid)], text=True, stderr=subprocess.DEVNULL
                )
            except Exception:
                out = ""
            for raw in out.split():
                try:
                    collect(int(raw))
                except ValueError:
                    pass
        ordered.append(pid)

    for raw in pids:
        if isinstance(raw, str) and raw.isdigit():
            collect(int(raw))
    for pid in ordered:
        for target in (-pid, pid):
            try:
                os.kill(target, sig)
            except OSError:
                pass


def kill_tree_command(signal_name: str, *pids: str) -> str:
    """Shell command that signals each pid, its group, children, and group mates."""
    nums = [p for p in pids if isinstance(p, str) and p.isdigit() and p not in {"0", "1"}]
    if not nums:
        return "true"
    args = " ".join(shlex.quote(part) for part in (signal_name, *nums))
    return f"python3 -c {shlex.quote(_KILL_TREE_PY)} {args}"


def wrap_launch(command: str, path: str) -> str:
    """``command`` plus a probe recording the launching shell's pid and group.

    Appended on its own line so the command itself is untouched — it still sets
    the exit status, which is restored after the probe runs. `ps` is asked for
    the group rather than it being assumed from ``$$``: whether the shell *leads*
    its group depends on the backend, and sweeping a group we do not lead would
    reach processes that are not ours.
    """
    return (
        f"{command}\n"
        f"__garuda_rc=$?\n"
        f"mkdir -p {shlex.quote(LAUNCH_DIR)} 2>/dev/null\n"
        f"printf '%s %s\\n' \"$$\" \"$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')\" "
        f"> {shlex.quote(path)} 2>/dev/null\n"
        f"exit $__garuda_rc"
    )


def parse_launch(text: str) -> dict[str, str] | None:
    """``{"pid", "pgid"}`` from a probe's output, or None if it did not run."""
    parts = (text or "").split()
    if len(parts) < 2 or not (parts[0].isdigit() and parts[1].isdigit()):
        return None
    return {"pid": parts[0], "pgid": parts[1]}


async def read_launch(env: Any, path: str) -> dict[str, str] | None:
    """Collect and remove one launch record. Never raises."""
    try:
        result = await env.execute(
            f"cat {shlex.quote(path)} 2>/dev/null; rm -f {shlex.quote(path)} 2>/dev/null",
            timeout=15.0,
        )
    except Exception:
        logger.debug("Could not read launch record %s", path, exc_info=True)
        return None
    return parse_launch(result.stdout or "")

# A shell that has already returned may have forked a child that has not reached
# exec() yet, so the very first probe can legitimately see nothing. Wait this long
# and look again before concluding a launch left nothing behind.
SWEEP_SETTLE_SEC = 0.5

# Grace between a signal and the probe that checks whether it worked.
SWEEP_TERM_GRACE_SEC = 0.6
SWEEP_KILL_GRACE_SEC = 0.4

# One probe of the process table for `pattern`, printing only plausible targets.
#
# Four exclusions matter and none is optional:
#   * `$$`/`$PPID` — this very shell was invoked with `pattern` inside its own
#     argv, so `pgrep -f` matches it. Without this the sweep "finds" itself,
#     reports a kill, and declares a workspace clean that still has a server on it.
#   * pid 1 — never signal the container's init.
#   * zombies (STAT Z) — already dead, awaiting init reaping. On Ubuntu CI under
#     load, a SIGKILLed child reparents to init and lingers as defunct for a
#     beat; `pgrep -f` still lists it and `os.kill(pid, 0)` still succeeds, so
#     without this the sweep reports a leak that the kernel has already handled.
#   * vanished pids (empty `ps`) — TOCTOU between `pgrep` and verification.
#     Proven on Ubuntu CI (run 35699706082): the probe's own `$(pgrep | head)`
#     command-substitution subshell inherits the pattern in its argv, so `pgrep`
#     lists it; it exits before the verification `ps` runs, `ps` prints nothing,
#     and the old code fell through to `echo` — reporting a pid whose
#     `/proc/<pid>` no longer exists as a surviving leak, deterministically.
#     A pid that is gone is by definition not a leak.
# The `pgrep` case-match drops the transient forks of this pipeline for the same
# reason; an agent-started process whose command line contains "pgrep" is not a
# case worth keeping the false positives for.
_PROBE_SCRIPT = """\
for p in $(pgrep -f {pattern} 2>/dev/null | head -40); do
  [ "$p" = "$$" ] && continue
  [ "$p" = "$PPID" ] && continue
  [ "$p" = "1" ] && continue
  c=$(ps -o command= -p "$p" 2>/dev/null)
  [ -z "$c" ] && continue
  case "$c" in *pgrep*) continue;; esac
  s=$(ps -o stat= -p "$p" 2>/dev/null)
  case "$s" in ""|Z*) continue;; esac
  echo "$p"
done"""

# Everything still in the launch's process group. `ps -Ao pid=,pgid=` is in POSIX
# and reads the kernel's own record of group membership, so nothing here depends
# on what a process called itself. The probing shell is excluded as before: it
# is in its own group, but a backend that does not give it one would otherwise
# make the sweep a candidate for its own kill list. Each candidate is rechecked
# with a second `ps`: zombies (already SIGKILLed, awaiting init reaping, which
# on loaded Ubuntu runners lags the final probe) and vanished pids (TOCTOU —
# a pid that is gone is by definition not a leak) are both skipped.
_GROUP_PROBE_SCRIPT = """\
ps -Ao pid=,pgid= 2>/dev/null | while read -r p g; do
  [ "$g" = {pgid} ] || continue
  [ "$p" = "$$" ] && continue
  [ "$p" = "$PPID" ] && continue
  [ "$p" = "1" ] && continue
  st=$(ps -o stat= -p "$p" 2>/dev/null)
  case "$st" in ""|Z*) continue;; esac
  echo "$p"
done"""


# Shell operators that end one command and start the next.
_SEPARATORS = frozenset({";", "&&", "||", "&"})
# Leading words that run another program rather than being it.
_WRAPPERS = frozenset({"sudo", "env", "time", "nice", "stdbuf", "exec", "nohup", "setsid"})
# Text the shell would expand or glob, so argv will not contain it literally.
_EXPANDED = re.compile(r"[$`*?\[{\n]|^~")
# The metacharacters of POSIX ERE, which is what `pgrep -f` speaks. `re.escape`
# also escapes space and `-`, whose escaped forms ERE leaves undefined.
_ERE_SPECIAL = re.compile(r"([.\[\]{}()*+?^$|\\])")


def _ere_escape(text: str) -> str:
    """``text`` as a literal for both POSIX ERE (``pgrep``) and Python ``re``."""
    return _ERE_SPECIAL.sub(r"\\\1", text)


# `<<WORD`, `<<-WORD`, `<<'WORD'`, `<<"WORD"`, `<<\WORD`; not the `<<<` here-string.
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*\\?(['\"]?)([A-Za-z_][\w.-]*)\2")


def _blank_heredoc_bodies(command: str) -> str:
    """The command with each heredoc body blanked; its text is data, not commands.

    Blanking keeps every index and newline. The scan is repeated after each body
    so a quote character inside one body cannot hide the next `<<`. An
    unterminated body runs to the end of the text, as it does in bash.
    """
    after = 0  # where to look for the next `<<`
    resume = 0  # where the next body may start: after the previous terminator
    while "<<" in command[after:]:
        live = {
            item.index
            for item in scan_shell(command, comments=True).characters
            if not (item.quote or item.escaped or item.comment)
        }
        match = next(
            (m for m in _HEREDOC.finditer(command, after) if m.start() in live), None
        )
        if match is None:
            break
        newline = command.find("\n", match.end())
        if newline < 0:
            break
        # A second heredoc on the same line takes the body after the first one.
        start = max(newline + 1, resume)
        strip_tabs, word = match.group(1) == "-", match.group(3)
        position, end, resume = start, len(command), len(command)
        while position < len(command):
            line_end = command.find("\n", position)
            line_end = len(command) if line_end < 0 else line_end
            line = command[position:line_end]
            if (line.lstrip("\t") if strip_tabs else line) == word:
                end, resume = position, line_end + 1
                break
            position = line_end + 1
        body = "".join(ch if ch == "\n" else " " for ch in command[start:end])
        command = command[:start] + body + command[end:]
        after = match.end()
    return command


def _background_operators(command: str) -> list[int]:
    """Indexes of each `&` that sends a job to the background.

    An `&` counts when it is outside quotes, escapes, comments and heredoc
    bodies, and is not part of `&&`, `&>`/`&>>`, `>&`, `<&`, `|&` or a `case`
    terminator (`;&`, `;;&`). Lexical, not a parser: an unquoted `&` in
    `$((a & b))` also counts, which errs toward instrumenting the launch — the
    process-group handle is exact, so that is the safe direction.
    """
    if "&" not in command:
        return []
    if "<<" in command:
        command = _blank_heredoc_bodies(command)
    found = []
    for item in scan_shell(command, comments=True).characters:
        if item.char != "&" or item.quote or item.escaped or item.comment:
            continue
        before = command[item.index - 1] if item.index else ""
        after = command[item.index + 1] if item.index + 1 < len(command) else ""
        if before in ("&", ">", "<", "|", ";") or after in ("&", ">"):
            continue
        found.append(item.index)
    return found


def _launch_tokens(command: str) -> list[str]:
    """The words of the command left running, split the way the shell would.

    Quote-aware, so a `;` or `&&` inside a quoted argument does not cut the
    command in the wrong place. Commands end at `;`, `&&`, `||`, `&` and an
    unquoted newline. The launch is the last command sent to the background
    with `&` — not whatever foreground command follows it (`... & echo started`)
    — or, when nothing was, the last command. Heredoc bodies are data, so a
    `cmd &` line inside one never becomes the pattern.
    """
    if "<<" in command:
        command = _blank_heredoc_bodies(command)
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
        lexer.whitespace_split = True
        lexer.whitespace = " \t\r"  # a newline ends a command, like `;`
        tokens = list(lexer)
    except ValueError:
        # Unbalanced quotes: the shell would refuse it. Split on whitespace and
        # operator runs, as the lexer does, so the segment choice below is the
        # same; nothing is removed from inside a word (`/opt/nohup/srv`).
        tokens = re.findall(r"[();<>|&\n]+|[^\s();<>|&]+", command)
    segments: list[tuple[list[str], bool]] = [([], False)]
    for token in tokens:
        if not token.strip("();<>|&\n"):  # an operator: subshell parens are not argv
            newline = "\n" in token
            token = token.replace("(", "").replace(")", "").replace("\n", "")
            if token in _SEPARATORS or (newline and not token):
                segments[-1] = (segments[-1][0], token == "&")
                segments.append(([], False))
                continue
            if not token:
                continue
        segments[-1][0].append(token)
    candidates = [(words, bg) for words, bg in segments if words and words != ["disown"]]
    backgrounded = [words for words, bg in candidates if bg]
    if backgrounded:
        return backgrounded[-1]
    return candidates[-1][0] if candidates else []


def _fd_number_before(token: str, command: str) -> bool:
    """True when ``token`` is a file-descriptor prefix such as the 2 of ``2>&1``."""
    return token.isdigit() and bool(re.search(rf"(?<![^\s;&|(]){token}[<>]", command))


# Wrappers that run the next word as the command without detaching it, and the
# options of each that take a separate value (`sudo -u www nginx`).
_RUNNERS: dict[str, frozenset[str]] = {
    "sudo": frozenset(
        {"-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "--user", "--group",
         "--close-from", "--chdir", "--host", "--prompt", "--role", "--type", "--other-user"}
    ),
    "env": frozenset({"-u", "-C", "-S", "--unset", "--chdir", "--split-string"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "stdbuf": frozenset({"-i", "-o", "-e", "--input", "--output", "--error"}),
    "timeout": frozenset({"-s", "-k", "--signal", "--kill-after"}),
    "time": frozenset(),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
}
# Words that open a compound command; what follows them is in command position.
_KEYWORDS = frozenset({"if", "then", "do", "else", "elif", "while", "until", "!", "{"})
# Shells (and `su`) whose `-c` string, and `eval` whose arguments, are commands.
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh", "su"})
# A leading redirection (`>log cmd`, `2> err cmd`), which is not the command word.
_REDIRECT = re.compile(r"^\d*(<|>|&>)")


def _segments(command: str) -> list[list[str]]:
    """The words of each simple command, split where the shell would.

    Cuts at every unquoted, unescaped operator character outside comments and
    heredoc bodies (`;`, `&`, `|`, `(`, `)`, a newline, a backtick), so a
    command substitution or subshell starts a segment of its own. A
    backslash-newline joins the lines, and the `&`/`|` of `>&`, `<&` and `>|`
    is part of the redirection. Lexical, not a parser.
    """
    if "<<" in command:
        command = _blank_heredoc_bodies(command)
    pieces, current = [], []
    for item in scan_shell(command, comments=True).characters:
        if item.comment:
            if item.char == "\n":
                pieces.append("".join(current))
                current = []
            continue
        if item.char == "\n" and item.escaped:
            # A backslash-newline continues the line: the shell drops both.
            if current and current[-1] == "\\":
                current.pop()
            continue
        if (
            not (item.quote or item.escaped)
            and item.char in ";&|()\n`"
            # `>&`, `<&` and `>|` are redirections, not control operators.
            and not (item.char in "&|" and current and current[-1] in "<>")
        ):
            pieces.append("".join(current))
            current = []
            continue
        current.append(item.char)
    pieces.append("".join(current))
    segments = []
    for piece in pieces:
        try:
            words = shlex.split(piece, comments=False, posix=True)
        except ValueError:  # unbalanced quote: the shell refuses it anyway
            words = piece.split()
        if words:
            segments.append(words)
    return segments


def _command_word(words: list[str]) -> list[str]:
    """``words`` from the program actually run: past assignments and wrappers."""
    while words:
        head = words[0]
        if re.match(r"^\w+=", head) or head in _KEYWORDS:
            words = words[1:]
        elif _REDIRECT.match(head):
            # `>log` carries its target; a bare `>` takes the next word.
            words = words[2:] if _REDIRECT.sub("", head) == "" else words[1:]
        elif head.rsplit("/", 1)[-1] in _RUNNERS:
            valued = _RUNNERS[head.rsplit("/", 1)[-1]]
            words = words[1:]
            while words and words[0].startswith("-") and words[0] != "-":
                words = words[2:] if words[0] in valued else words[1:]
            if head.rsplit("/", 1)[-1] == "timeout" and words:
                words = words[1:]  # the duration
        else:
            break
    return words


def _detaches(command: str, depth: int = 0) -> bool:
    """True when some segment runs a detacher or daemoniser as its command.

    Only the command word counts, so `nohup`, `setsid` or `nginx` as an argument,
    a file name, a path or quoted text (`cat nohup.out`, `grep -rn setsid src/`,
    `git commit -m "... nohup ..."`) is not a launch. The string a shell runs
    with `-c`, and the arguments of `eval`, are checked as commands too.
    """
    for segment in _segments(command):
        words = _command_word(segment)
        if not words:
            continue
        name = words[0].rsplit("/", 1)[-1]
        args = [w for w in words[1:] if not w.startswith("-")]
        if name in _DETACHERS or name in _DAEMONISERS:
            return True
        if name == "systemctl" and args[:1] == ["start"]:
            return True
        if name == "service" and words[2:3] == ["start"]:
            return True
        if depth < 3 and name == "eval" and _detaches(" ".join(words[1:]), depth + 1):
            return True
        if depth < 3 and name in _SHELLS:
            flag = next(
                (i for i, w in enumerate(words) if re.match(r"^-[a-zA-Z]*c[a-zA-Z]*$", w)), None
            )
            if flag is not None and flag + 1 < len(words):
                if _detaches(words[flag + 1], depth + 1):
                    return True
    return False


def is_backgrounding(command: str) -> bool:
    if not command:
        return False
    return bool(_background_operators(command) or _detaches(command))


def _launch_words(command: str) -> list[str] | None:
    """The literal argv prefix of the launch, or None if too vague to sweep on.

    A fallback, not the primary handle. Reconstructing a pattern from the command
    text assumes the process's argv still resembles what was typed, and it often
    does not: on macOS ``/usr/bin/python3 server.py`` re-execs as
    ``.../Python.app/Contents/MacOS/Python server.py``, which the pattern
    ``python3 server.py`` cannot match — the process is left running and the
    sweep reports a clean workspace. Process groups are exact; this is for
    launches that leave the group (``nohup``, ``setsid``, daemonisers).

    The words are the literal start of the argv — flags included, since a
    pattern that skips ``-m`` in ``python3 -m http.server`` can never match —
    cut before the first redirection, pipe or word the shell
    would expand.

    Deliberately conservative. The pattern must name a concrete program *and* at
    least one argument, because sweeping on a bare interpreter name would kill
    unrelated processes — including, in a local workspace, the agent's own.
    """
    tokens = [t for t in _launch_tokens(command) if not re.match(r"^\w+=", t)]
    while tokens and tokens[0] in _WRAPPERS:
        tokens = tokens[1:]
        while tokens and tokens[0].startswith("-"):
            tokens = tokens[1:]
    kept: list[str] = []
    for token in tokens:
        if not token.strip("<>|&"):  # redirection or pipe
            if kept and _fd_number_before(kept[-1], command):
                kept.pop()
            break
        if _EXPANDED.search(token):
            break
        kept.append(token)
    if len(kept) < 2:
        return None
    # Require a distinguishing argument, e.g. the script path.
    if all(t.startswith("-") for t in kept[1:]):
        return None
    return [kept[0].rsplit("/", 1)[-1], *kept[1:]]


def process_pattern(command: str) -> str | None:
    """A ``pgrep -f`` pattern matching just this launch, or None if too vague.

    The words of :func:`_launch_words`, each escaped for POSIX ERE and joined
    with single spaces, so the pattern asserts exactly the adjacency argv has.
    """
    words = _launch_words(command)
    return " ".join(_ere_escape(w) for w in words) if words else None


def process_label(command: str) -> str | None:
    """The words :func:`process_pattern` matches, as command text a person reads.

    Reports show this, never the escaped pattern (``http.server``, not
    ``http\\.server``).
    """
    words = _launch_words(command)
    return shlex.join(words) if words else None


def _label(entry: dict[str, Any]) -> str | None:
    """What reports show for a launch: its command words, not the regex."""
    return entry.get("label", entry.get("pattern"))


@dataclass
class SideEffectLedger:
    """Mutations performed during a run, and the cleanup they imply."""

    files_written: set[str] = field(default_factory=set)
    processes: list[dict[str, Any]] = field(default_factory=list)
    swept: list[dict[str, Any]] = field(default_factory=list)
    listeners_before: str = ""
    listeners_after: str = ""
    _seen_patterns: set[tuple[str | None, str | None]] = field(default_factory=set)

    # -- recording ---------------------------------------------------------

    def observe(self, call: ToolCall, result: ToolResult) -> None:
        """Note anything this tool call changed. Never raises."""
        try:
            self._observe(call, result)
        except Exception:  # bookkeeping must never break a turn
            logger.debug("Side-effect bookkeeping failed for %s", call.name, exc_info=True)

    def _observe(self, call: ToolCall, result: ToolResult) -> None:
        name = call.name
        args = call.arguments or {}
        if name == "lsp_apply":
            for file in result.metadata.get("files", []):
                if file.get("status") in {"applied", "rollback_failed"}:
                    self.files_written.add(file["path"])
            return
        if name in _WRITE_TOOLS:
            if not result.is_error:
                self.files_written.add(str(args.get("path") or args.get("file_path") or ""))
                self.files_written.discard("")
            return
        if name != "bash":
            return
        command = args.get("command")
        if not isinstance(command, str) or not is_backgrounding(command):
            return
        # Deliberately recorded even when the call reported an error. A launch
        # that keeps the shell's stdout open blocks until the tool times out, so
        # the tool reports failure while the process is very much alive — the
        # exact case that most needs sweeping.
        pattern = process_pattern(command)
        # The group is the real handle; the pattern is a fallback for launches
        # that leave it. Either alone is a reason to record, so a command too
        # vague to pattern-match is still swept by group.
        pgid = self._launch_pgid(result)
        if pgid is None and pattern is None:
            return
        key = (pgid, pattern)
        if key in self._seen_patterns:
            return
        self._seen_patterns.add(key)
        self.processes.append(
            {
                "command": command.strip()[:300],
                "pattern": pattern,
                "label": process_label(command),
                "pgid": pgid,
            }
        )

    @staticmethod
    def _launch_pgid(result: ToolResult) -> str | None:
        """The process group of the shell that ran the command, when it led one.

        Declined when the shell is not its own group leader: the group then
        belongs to something else — a persistent shell serving every command of
        the run, or the harness itself — and sweeping it would kill far more than
        this launch. Falling back to the pattern is the lesser failure.
        """
        launch = (result.metadata or {}).get("launch")
        if not isinstance(launch, dict):
            return None
        pid, pgid = launch.get("pid"), launch.get("pgid")
        if not (isinstance(pgid, str) and pgid.isdigit() and pgid not in ("0", "1")):
            return None
        return pgid if pgid == pid else None

    # -- reporting ---------------------------------------------------------

    @property
    def has_pending(self) -> bool:
        return bool(self.processes)

    def summary(self) -> dict[str, Any]:
        return {
            "files_written": sorted(self.files_written),
            "processes_started": [p["command"] for p in self.processes],
            "processes_killed": [_label(s) for s in self.swept if s.get("killed")],
            # Signalled and still alive at the last probe. Kept separate from
            # `processes_killed` so "we tried" is never read as "it is gone".
            "processes_surviving": [_label(s) for s in self.swept if s.get("survivors")],
            "listeners_after": self.listeners_after,
        }

    def render(self) -> str:
        """Human-readable cleanup report for the transcript."""
        lines = ["[cleanup] Pre-completion sweep of side effects created during this run:"]
        if not self.processes:
            lines.append("  - no background processes were started by you")
        for entry in self.swept:
            if entry.get("survivors"):
                state = "STILL RUNNING after TERM and KILL"
            elif entry.get("killed"):
                state = "terminated"
            elif entry.get("error"):
                state = "not checked (the sweep failed)"
            else:
                # No probe ever saw it. It may have exited, or it may be running
                # under an argv the pattern cannot match: never claim "stopped".
                state = "not found (no matching process seen; it may have exited)"
            lines.append(f"  - {state}: {_label(entry)}  (from `{entry['command']}`)")
        lines.append(
            "  Verification below runs against the workspace in this state — the state "
            "anyone inspecting it after you would see. If the task needs a process running, "
            "it must be started by a script in the workspace, not left alive by you."
        )
        return "\n".join(lines)

    # -- cleanup -----------------------------------------------------------

    async def sweep(self, env: Any) -> None:
        """Terminate agent-started background processes; record what happened.

        Probe, signal, and then *probe again*: a single pre-kill `pgrep` answers
        the wrong question. It cannot see a child that has not reached exec() yet
        (the launching shell returns first), and finding a pid is not evidence
        the signal landed — a process that ignores TERM, or a group whose leader
        dies while a child keeps the port, both read as "killed" to a one-shot
        sweep. Absence is only ever established by looking after the fact.

        Best-effort by construction: a workspace where cleanup fails is still
        worth verifying, and an exception here must not become a task failure.
        """
        for entry in self.processes[:MAX_SWEEP_TARGETS]:
            self.swept.append({**entry, **await self._sweep_one(env, entry)})
        # Only worth a round trip when something was actually running; on most
        # runs there is nothing to sweep and nothing to report.
        if any(e.get("killed") or e.get("survivors") for e in self.swept):
            self.listeners_after = await self._listeners(env)

    async def _sweep_one(self, env: Any, entry: dict[str, Any]) -> dict[str, Any]:
        """Drive one launch to confirmed absence, or report what survived."""
        pgid, pattern = entry.get("pgid"), entry.get("pattern")
        try:
            pids = await self._probe(env, pgid, pattern)
            if not pids:
                # Nothing yet — but "yet" is the operative word for a launch that
                # has only just been forked. Look once more before believing it.
                await asyncio.sleep(SWEEP_SETTLE_SEC)
                pids = await self._probe(env, pgid, pattern)
            if not pids:
                return {"killed": False, "survivors": []}
            for signal_name, grace in (
                ("TERM", SWEEP_TERM_GRACE_SEC),
                ("KILL", SWEEP_KILL_GRACE_SEC),
                ("KILL", SWEEP_KILL_GRACE_SEC),
            ):
                targets = list(pids)
                if pgid:
                    targets.append(pgid)
                await self._signal(env, targets, signal_name)
                await asyncio.sleep(grace)
                pids = await self._probe(env, pgid, pattern)
                if not pids:
                    return {"killed": True, "survivors": []}
            # Signalled and still there: say so rather than claiming a clean box.
            return {"killed": True, "survivors": pids}
        except Exception:
            logger.debug("Sweep failed for %s / %s", pgid, pattern, exc_info=True)
            return {"killed": False, "survivors": [], "error": True}

    async def _probe(
        self, env: Any, pgid: str | None, pattern: str | None
    ) -> list[str]:
        """PIDs still alive from this launch, by group and then by pattern.

        Both sources are consulted because they fail in opposite directions. The
        group is exact but empty for a launch that left it (``setsid``, ``nohup``,
        a self-daemonising server); the pattern survives that but only matches
        when the process's argv still resembles the command that was typed.
        """
        found: list[str] = []
        if pgid:
            found.extend(await self._probe_group(env, pgid))
        if pattern:
            found.extend(await self._probe_pattern(env, pattern))
        # Order-preserving dedupe: the same pid can answer to both probes.
        return list(dict.fromkeys(found))

    async def _probe_group(self, env: Any, pgid: str) -> list[str]:
        """PIDs still in the launching shell's process group.

        No argv matching: membership of that group *is* the evidence that this
        run started the process, so an interpreter that rewrote its own command
        line is caught exactly like one that did not.
        """
        result = await env.execute(_GROUP_PROBE_SCRIPT.format(pgid=shlex.quote(pgid)), timeout=15.0)
        return [p for p in (result.stdout or "").split() if p.isdigit() and p != "1"]

    async def _probe_pattern(self, env: Any, pattern: str) -> list[str]:
        """PIDs currently matching ``pattern``, excluding the probe's own shell."""
        result = await env.execute(
            _PROBE_SCRIPT.format(pattern=shlex.quote(pattern)), timeout=15.0
        )
        return [p for p in (result.stdout or "").split() if p.isdigit() and p != "1"]

    async def _signal(self, env: Any, pids: list[str], signal_name: str) -> None:
        """Signal each pid and its process group, ignoring the ones already gone."""
        if type(env).__name__ == "LocalEnvironment":
            apply_kill_tree(signal_name, *pids)
            return
        await env.execute(kill_tree_command(signal_name, *pids), timeout=30.0)

    async def _listeners(self, env: Any) -> str:
        for probe in _LISTENER_PROBES:
            try:
                result = await env.execute(probe, timeout=15.0)
            except Exception:
                continue
            if result.exit_code == 0 and (result.stdout or "").strip():
                return (result.stdout or "").strip()[:2000]
        return ""
