import fnmatch
import os
import posixpath
import re
import shlex
import sys
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Awaitable, Callable

from garuda.core.path_identity import path_forms, path_patterns
from garuda.core.shell_syntax import SHELL_BLANKS, has_history_reference, shell_lexer
from garuda.core.shell_syntax import strip_simple_comments as _without_shell_comments

ApprovalHandler = Callable[[str], Awaitable[bool]]

_active_workspace: ContextVar[str | None] = ContextVar("permission_workspace", default=None)


@contextmanager
def permission_workspace(workspace_root: str | None):
    """Bind path screening to this async run without mutating shared policies."""
    token = _active_workspace.set(os.path.abspath(workspace_root) if workspace_root else None)
    try:
        yield
    finally:
        _active_workspace.reset(token)


class PermissionDecision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


_DECISION_PRECEDENCE = {
    PermissionDecision.ALLOW: 0,
    PermissionDecision.ASK: 1,
    PermissionDecision.DENY: 2,
}


def _strictest(*decisions: PermissionDecision) -> PermissionDecision:
    """Return the strictest decision (DENY > ASK > ALLOW)."""
    return max(decisions, key=lambda d: _DECISION_PRECEDENCE[d])


@dataclass
class _PolicySource:
    """The strongest observed check, captured without a second policy evaluation."""

    decision: PermissionDecision = PermissionDecision.ALLOW
    source: str | None = None
    mode: str | None = None


_policy_source: ContextVar[_PolicySource | None] = ContextVar("policy_source", default=None)


def _policy_decision(decision: PermissionDecision, source: str, mode: str) -> PermissionDecision:
    trace = _policy_source.get()
    if trace is not None and (trace.source is None or
                             _DECISION_PRECEDENCE[decision] > _DECISION_PRECEDENCE[trace.decision] or
                             (decision == trace.decision and trace.source == "mode" and source != "mode")):
        trace.decision, trace.source, trace.mode = decision, source, mode
    return decision


def _malformed_argument(tool_name: str, arguments: dict) -> str | None:
    """Why a screened argument cannot be screened, or None when all are usable.

    The screen runs before a tool validates its own arguments, so a model's
    wrong type must become a refusal here rather than an exception that ends
    the run (#1013). ``command``/``cwd`` of ``None`` keep meaning "absent";
    a read/write ``path`` must be a string when the key is present.
    """
    checks: list[tuple[str, object, bool]] = []
    if tool_name in COMMAND_TOOLS:
        name = COMMAND_TOOLS[tool_name]
        checks += [(name, arguments.get(name), True), ("cwd", arguments.get("cwd"), True)]
    elif tool_name in WRITE_TOOLS | READ_TOOLS:
        if "path" in arguments:
            checks.append(("path", arguments["path"], False))
    elif tool_name in SEARCH_TOOLS:
        # Non-strings here are str()-cast by the screen; only a NUL is unusable.
        checks += [(arg, value, True) for arg in SEARCH_TOOLS[tool_name]
                   if isinstance(value := arguments.get(arg), str)]
    for name, value, none_is_absent in checks:
        if value is None and none_is_absent:
            continue
        if not isinstance(value, str):
            return f"`{name}` must be a string"
        if "\x00" in value:
            return f"`{name}` must not contain a NUL byte"
    return None


async def _evaluate_tool(engine, tool_name: str, arguments: dict) -> tuple[bool, str | None]:
    trace = _PolicySource()
    token = _policy_source.set(trace)
    try:
        decision, reason = engine.decide(tool_name, arguments)
    finally:
        _policy_source.reset(token)
    broker = getattr(engine, "approval_broker", None)
    if broker is not None and decision != PermissionDecision.ASK:
        known = trace.decision == decision
        return await broker.record_policy(tool_name, decision, reason,
                                    source=trace.source if known else None, mode=trace.mode if known else None,
                                    engine=engine)
    return await _resolve_decision(decision, reason, tool_name, arguments, engine.approval_handler)


# Shell metacharacters that chain/redirect/substitute a second command. A command
# containing any of these must not ride behind an allow-prefix fast-path.
_SHELL_CHAIN_RE = re.compile(r"[;|&\n<>]|\$\(|`")


# Flag clusters that mean "recursive" and "force" to `rm`, in either order, as
# short bundles (-rf/-fr/-Rf), separate flags, or long options. The previous
# `rm\s+-rf\s+/` matched one spelling of many: `rm -fr /` and
# `rm --recursive --force /` both walked straight through.
_RM_RECURSIVE = r"(?:-[a-z]*r[a-z]*\b|--recursive\b|-[a-z]*R[a-z]*\b)"
_RM_FORCE = r"(?:-[a-z]*f[a-z]*\b|--force\b)"
# Root, or a variable/glob that expands to it (`rm -rf "$DIR"/` with DIR unset).
_ROOT_TARGET = r"(?:/|/\*|\$(?:\w+|\{\w+\})(?:/\*?)?|~(?:/\*?)?)\s*$"
# A command name as a whole word: not preceded or followed by a word character or
# hyphen. A negative boundary, so any other neighbour (`=`, `{`, `$`, an operator,
# a quote, `/`) still counts as a word edge and the check fails closed.
_CMD_WORD_START = r"(?<![\w-])"
_CMD_WORD_END = r"(?![\w-])"

DENY_COMMAND_PATTERNS = [
    # rm, with recursive+force in any order/spelling, targeting root. `git rm` is
    # excluded: it stages a deletion in the index, it does not unlink a tree.
    re.compile(
        rf"(?<!git )\brm\s+(?:{_RM_RECURSIVE}|{_RM_FORCE}|\s)*"
        rf"(?:{_RM_RECURSIVE}\s+{_RM_FORCE}|{_RM_FORCE}\s+{_RM_RECURSIVE}|-[a-z]*[rR][a-z]*f|"
        rf"-[a-z]*f[a-z]*[rR])[a-z]*\s+{_ROOT_TARGET}",
        re.IGNORECASE,
    ),
    # Formatting a disk, in any spelling: the `mkfs -t ext4` front end, `mkfs.<type>`,
    # a path (`/sbin/mkfs`), and `mke2fs` (the binary behind `mkfs.ext*`). Matched as
    # a word, so text such as `echo mkfsdocs` or `mkfs-notes.md` is not refused. The
    # old `mkfs\.` match anywhere is kept, so nothing denied before is allowed now.
    re.compile(rf"mkfs\.|{_CMD_WORD_START}(?:mkfs|mke2fs){_CMD_WORD_END}", re.IGNORECASE),
    # `dd` writing to a block device, in either operand order — `dd of=… if=…` is
    # the same command as `dd if=… of=…`. Only a /dev/ *target* is denied: an
    # ordinary `dd if=in.img of=out.img` is a file copy, and blanket-denying every
    # `dd if=` (as this list used to) blocked legitimate work.
    re.compile(r"\bdd\b(?=[^|;&]*\bof=\s*/dev/)", re.IGNORECASE),
    re.compile(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;", re.IGNORECASE),
]

ASK_COMMAND_PATTERNS = [
    # Any recursive rm, not just the `-rf` spelling. `check_command` decides this
    # primarily from tokenized argv (`_has_recursive_rm`), which sees a flag after
    # an operand (`rm ./build -r`); this text pattern stays as a fail-closed
    # fallback for text the token walk cannot see, such as `bash -c 'rm -r x'`.
    re.compile(rf"(?<!git )\brm\s+(?:[a-z-]*\s+)*{_RM_RECURSIVE}", re.IGNORECASE),
    # Reading a raw device is exfiltration-shaped rather than destructive: ask.
    re.compile(r"\bdd\b(?=[^|;&]*\bif=\s*/dev/)", re.IGNORECASE),
    # Other disk formatters. Ask rather than deny: `mkswap` on a swap file and a
    # listing-only `wipefs` are legitimate.
    re.compile(rf"{_CMD_WORD_START}(?:mkswap|wipefs){_CMD_WORD_END}", re.IGNORECASE),
    re.compile(r"\bsudo\b", re.IGNORECASE),
    re.compile(r"\bchmod\b", re.IGNORECASE),
    re.compile(r"\bchown\b", re.IGNORECASE),
    # Piping a download into a shell, via curl or wget, to sh/bash/zsh/python.
    # `check_command` decides this primarily by token (`_downloads_into_interpreter`),
    # which sees paths, wrappers and substitutions; these stay as text fallbacks.
    re.compile(r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?(?:ba|z|d)?sh\b", re.IGNORECASE),
    re.compile(r"\b(?:curl|wget)\b[^|;&]*\|\s*(?:sudo\s+)?python[23]?\b", re.IGNORECASE),
]

# Tools whose primary argument is a shell command that must be screened.
COMMAND_TOOLS = {
    "bash": "command",
    "bash_background": "command",
    "tmux_exec": "command",
}

# Search tools and the path-ish arguments to screen on each. These reach the
# filesystem through ``env.execute`` rather than the file tools, so without this
# they bypass ``path_rules`` entirely (``ls secrets/`` evading a deny rule that
# blocks ``read_file`` on the same directory).
SEARCH_TOOLS = {
    "grep": ("path", "glob"),
    "glob": ("path", "pattern"),
    "ls": ("path",),
    # The language-service tool sends the named file to a language server.
    "lsp": ("path",),
}

# Canonical classification of file-operation tools that modify the filesystem.
# The side-effect ledger takes an immutable import-time snapshot of this set.
# `notebook_edit` does not ship today; retaining it preserves the existing
# classification for a future implementation.
WRITE_TOOLS = {"write_file", "edit", "multi_edit", "notebook_edit", "lsp_apply"}

# File-operation tools that only read.
READ_TOOLS = {"read_file", "read_pdf", "read_spreadsheet", "image_read"}

READONLY_DENIED_TOOLS = {
    "lsp_apply",
    "code_cell",
    "write_file",
    "edit",
    "multi_edit",
    "notebook_edit",
    "python_codemod",
    "tmux_exec",
    "bash_background",
    "kill_task",
    "integrate_editing_worker",
    "fan_out_editing_workers",
    "debug_launch",
    "debug_control",
    "debug_variables",
}


# The built-in ``browser`` tool (#979) drives the user's real, signed-in browser
# through a local bridge. One tool, one ``action`` argument; the action decides
# the risk. Read actions observe pages (``scroll`` is a fixed Garuda-owned
# snippet, not caller JavaScript); act actions can change a website's state or
# run arbitrary page code. Anything else is refused.
BROWSER_TOOL = "browser"
BROWSER_READ_ACTIONS = frozenset({
    "navigate", "read_page", "snapshot", "find", "wait", "screenshot", "list_tabs", "scroll",
})
BROWSER_ACT_ACTIONS = frozenset({
    "click", "fill", "send_keys", "evaluate", "upload", "cdp", "network",
})
BROWSER_ACTIONS = BROWSER_READ_ACTIONS | BROWSER_ACT_ACTIONS


def browser_rule_problem(key: object) -> str | None:
    """Why a ``tool_rules`` key naming one browser action is invalid, else None.

    ``browser`` covers every action; ``browser:<action>`` covers one and wins
    over ``browser``. A misspelt action would silently never match, so refuse it.
    """
    if not isinstance(key, str) or not key.startswith(f"{BROWSER_TOOL}:"):
        return None
    action = key.split(":", 1)[1]
    if action in BROWSER_ACTIONS:
        return None
    return (f"{key!r} names no browser action; use one of "
            f"{', '.join(sorted(BROWSER_ACTIONS))}")


# Linux and macOS refuse a longer path or path component (ENAMETOOLONG), so an
# attached tail beyond these limits cannot name a file and need not be screened.
_PATH_MAX = 4096
_NAME_MAX = 255


def _could_be_path(value: str) -> bool:
    return len(value) <= _PATH_MAX and all(len(part) <= _NAME_MAX for part in value.split("/"))


def command_path_tokens(command: str) -> list[str]:
    """Best-effort extraction of path-like operands from a shell command.

    Used to screen ``bash``/``tmux_exec`` arguments against ``path_rules`` so
    ``cat .env`` is caught by the same deny rule as ``read_file(".env")``. Flags
    themselves are skipped; everything else (including argv[0]) is screened. A
    value attached to an option or key is screened as an extra candidate: the
    text after each ``=`` (``--file=PATH``, ``if=PATH``, ``VAR=PATH``) and, for a
    short-option cluster, each suffix after an option letter (``-aPATH``,
    ``-rfPATH``). Extra candidates can only make a deny or ask rule stricter.
    Unbalanced quotes fall back to a whitespace split rather than failing open.
    """
    tokens = []
    # Always inspect raw text and raw shell lines. Comment interpretation and
    # heredoc quoting must never hide a literal denied operand.
    for text in {command, command.replace("\\\n", "")}:
        sources = {text, _without_shell_comments(text), *text.split("\n")}
        for source in sources:
            try:
                lexer = shell_lexer(source, punctuation_chars=";&|()<>")
                tokens.extend(lexer)
            except ValueError:
                tokens.extend(re.split(r"[ \t\n]+", source))
    candidates: set[str] = set()
    for token in tokens:
        if not token:
            continue
        if not token.startswith("-"):
            candidates.add(token)
        # Only tails that could be an openable path are kept, so a long
        # ``=``-heavy or ``-xxxx`` token (minified code in a heredoc) costs
        # bounded, not quadratic, work and memory.
        start = max(0, len(token) - _PATH_MAX - 1)
        candidates.update(
            tail for i in range(start, len(token))
            if token[i] == "=" and _could_be_path(tail := token[i + 1:])
        )
        if token.startswith("-") and not token.startswith("--"):
            # ``-xPATH`` / ``-rfPATH``: the value may follow any option letter of
            # the cluster, so screen the suffix after each leading letter. A
            # suffix starting more than NAME_MAX letters before the end of the
            # letter run has an impossible first component.
            end = 1
            while end < len(token) and token[end].isalnum():
                end += 1
            for index in range(max(2, end - _NAME_MAX), min(end, len(token) - 1) + 1):
                if _could_be_path(tail := token[index:]):
                    candidates.add(tail)
    candidates.discard("")
    return sorted(candidates)


def _removes_root_or_home(path: str) -> bool:
    normalized = posixpath.normpath(path)
    if normalized.startswith("/") and not normalized.strip("/"):
        return True
    if normalized in {"/*", "~", "~/*"}:
        return True
    return re.fullmatch(r"\$(?:\w+|\{\w+\})(?:/\*)?", normalized) is not None


def _rm_invocations(command: str) -> tuple[list[tuple[bool, bool, list[str]]], bool]:
    """Tokenize ``command`` and describe each ``rm`` it runs.

    Returns ``(recursive, force, operands)`` per ``rm`` invocation, plus whether
    shlex stopped early. Options are recognised wherever they sit before ``--``,
    as GNU ``rm`` permutes them; ``git rm`` is not an ``rm`` invocation.
    """
    lexer = shell_lexer(command, punctuation_chars=";&|()<>")
    tokens = []
    incomplete = False
    try:
        for token in lexer:
            tokens.append(token)
    except ValueError:
        incomplete = True
    invocations = []
    for index, token in enumerate(tokens):
        if token.rsplit("/", 1)[-1] != "rm" or (index and tokens[index - 1] == "git"):
            continue
        recursive = force = ended = False
        operands = []
        for argument in tokens[index + 1:]:
            if argument and all(char in ";&|()<>" for char in argument):
                break
            if argument == "--" and not ended:
                ended = True
            elif not ended and argument.startswith("--"):
                # GNU long options also accept unambiguous abbreviations.
                recursive |= len(argument) > 2 and "--recursive".startswith(argument)
                force |= len(argument) > 2 and "--force".startswith(argument)
            elif not ended and argument.startswith("-"):
                recursive |= "r" in argument or "R" in argument
                force |= "f" in argument
            else:
                operands.append(argument)
        invocations.append((recursive, force, operands))
    return invocations, incomplete


def _root_removal_decision(command: str, *, strip_comments: bool = True) -> PermissionDecision:
    """Deny literal root removal; require approval for incomplete tokenization.

    Keep the regex guards for expansion-shaped text; this token check covers
    literal operands, `--`, and normalized spellings without executing a shell.
    """
    if strip_comments:
        command = _without_shell_comments(command)
    invocations, incomplete = _rm_invocations(command)
    for recursive, force, operands in invocations:
        if recursive and force and any(
                _removes_root_or_home(path) for path in operands):
            return PermissionDecision.DENY
    if "\n" in command:
        # A heredoc body can confuse shlex without invalidating later commands.
        # Check each line for a hard refusal even if unrelated quotes happen to
        # balance across the body. Per-line uncertainty adds no further refusal.
        if any(_root_removal_decision(line, strip_comments=strip_comments) == PermissionDecision.DENY
               for line in command.split("\n")):
            return PermissionDecision.DENY
    return PermissionDecision.ASK if incomplete else PermissionDecision.ALLOW


def _has_recursive_rm(command: str) -> bool:
    """True when a tokenized ``rm`` in ``command`` carries a recursive option.

    Looks at the comment-stripped text and, like the root guard, at each line so
    a heredoc body that confuses shlex cannot hide a later ``rm dir -r``.
    """
    command = _without_shell_comments(command)
    texts = [command, *command.split("\n")] if "\n" in command else [command]
    return any(recursive for text in texts for recursive, _, _ in _rm_invocations(text)[0])


_DOWNLOADERS = frozenset({"curl", "wget"})
_INTERPRETER = r"(?:(?:ba|z|da|k)?sh|fish|python[23]?(?:\.\d+)?)"
_INTERPRETER_RE = re.compile(_INTERPRETER)
# Wrappers that run their operand as the command, and their value-taking options.
_COMMAND_WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"},
    "env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
    "command": set(), "exec": {"-a"}, "nohup": set(),
}
_ASSIGNMENT_RE = re.compile(r"[A-Za-z_]\w*=")
# An interpreter whose arguments run curl/wget through `<(…)`, `$(…)` or backticks.
_SUBSTITUTED_DOWNLOAD_RE = re.compile(
    rf"(?:^|[\s;&|(`])(?:[^\s;&|()<>'\"`]*/)?{_INTERPRETER}(?=[\s\"'])"
    r"[^;&|]*?(?:<\(|\$\(|`)\s*(?:[^\s;&|()<>'\"`]*/)?(?:curl|wget)\b",
    re.IGNORECASE,
)


def _stage_command(words: list[str]) -> str:
    """Basename of the word a pipeline stage runs, past assignments and wrappers."""
    index, value_options = 0, set()
    while index < len(words):
        word = words[index]
        if word and all(char in "(){" for char in word):
            index += 1
            continue
        if _ASSIGNMENT_RE.match(word):
            index += 1
            continue
        name = word.rsplit("/", 1)[-1]
        if name not in _COMMAND_WRAPPERS:
            return name
        value_options = _COMMAND_WRAPPERS[name]
        index += 1
        while index < len(words) and (words[index].startswith("-")
                                      or _ASSIGNMENT_RE.match(words[index])):
            if words[index] == "--":
                index += 1
                break
            index += 2 if words[index] in value_options else 1
    return ""


def _downloads_into_interpreter(command: str) -> bool:
    """True when curl/wget output reaches a shell or Python interpreter.

    Token walk over pipelines: a stage running curl/wget piped (directly or via
    later stages) into a stage whose command, past `sudo`/`env`/`command`/`exec`/
    `nohup` and assignments, has an interpreter basename. Process and command
    substitution feeding an interpreter is matched on the raw text, since shlex
    folds `"$(curl …)"` into one word. A guardrail heuristic, not a parser.
    """
    if _SUBSTITUTED_DOWNLOAD_RE.search(command):
        return True
    tokens = []
    try:
        for token in shell_lexer(command, punctuation_chars=";&|()<>"):
            tokens.append(token)
    except ValueError:
        pass
    stages: list[list[str]] = [[]]
    downloaded = False
    for token in [*tokens, ";"]:
        punctuation = bool(token) and all(char in ";&|()<>" for char in token)
        piped = punctuation and "|" in token and "||" not in token
        ends = punctuation and not piped and (
            ";" in token or "||" in token or token in {"&", "&&"})
        if not (piped or ends):
            stages[-1].append(token)
            continue
        stage = stages[-1]
        if downloaded and _INTERPRETER_RE.fullmatch(_stage_command(stage)):
            return True
        downloaded = downloaded or any(word.rsplit("/", 1)[-1] in _DOWNLOADERS for word in stage)
        if ends:
            downloaded = False
        stages.append([])
    return False


class PermissionEngine:
    """Policy engine screening tool calls, file paths, and shell commands.

    ``bash_rules`` supports three keys:

    - ``deny``: list of regexes; a match denies the command. Deny always wins.
    - ``allow_prefixes``: list of literal command prefixes (e.g. ``"git status"``,
      ``"npm test"``). After stripping leading whitespace, a command that equals
      an allowed prefix or starts with it followed by whitespace is ALLOWED
      immediately, skipping the ask patterns, only if both the original and
      continuation-joined spellings match without shell chaining.
    - ``ask``: list of regexes; a match requires interactive approval.

    Evaluation order for commands: deny (custom + built-in) -> allow_prefixes ->
    ask (custom + built-in) -> default allow. So a denied pattern can never be
    bypassed by an allow prefix.

    ``path_rules`` are screened on the file tools' ``path``, on the search tools'
    path/pattern arguments, and on path-like operands of shell commands, so a
    ``**/*.env`` deny rule covers ``read_file(".env")``, ``ls`` /``grep`` /``glob``
    targeting it, and ``cat .env`` alike.

    **Residual gap:** argument screening cannot see a command's *results*. A broad
    search (``grep '' .``) or an expanded wildcard still surfaces content from
    denied paths, because the denied path never appears as a literal argument.
    Path rules are a guardrail against casual/accidental access, not a
    confinement boundary — use a Docker workspace for untrusted code.
    """

    def __init__(
        self,
        mode: str = "smart",
        tool_rules: dict[str, str] | None = None,
        path_rules: dict[str, list[str]] | None = None,
        bash_rules: dict[str, list[str]] | None = None,
        approval_handler: ApprovalHandler | None = None,
        workspace_root: str | Path | None = None,
    ):
        self._mode = mode
        self._configured_workspace_root = os.path.abspath(workspace_root or Path.cwd())
        self._tool_rules = tool_rules or {}
        self._path_rules = path_rules or {}
        self._bash_rules = bash_rules or {}
        self._approval_handler = approval_handler
        self.approval_broker = None
        self._deny_paths = self._path_rules.get("deny", [])
        self._ask_paths = self._path_rules.get("ask", [])
        self._deny_bash = [re.compile(p) for p in self._bash_rules.get("deny", [])]
        self._ask_bash = [re.compile(p) for p in self._bash_rules.get("ask", [])]
        self._allow_prefixes = [
            p.strip() for p in self._bash_rules.get("allow_prefixes", []) if p and p.strip()
        ]

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def approval_handler(self) -> "ApprovalHandler | None":
        return self._approval_handler

    def snapshot_policy(self) -> dict:
        """Copy the rules actually used by this enforcer for authority binding."""
        return {"version": 1, "mode": self._mode, "workspace_root": self._workspace_root,
                "tools": dict(self._tool_rules),
                "deny_paths": list(self._deny_paths), "ask_paths": list(self._ask_paths),
                "deny_bash": [{"pattern": rule.pattern, "flags": rule.flags} for rule in self._deny_bash],
                "ask_bash": [{"pattern": rule.pattern, "flags": rule.flags} for rule in self._ask_bash],
                "allow_prefixes": list(self._allow_prefixes)}

    def install_approval_handler(self, handler: "ApprovalHandler | None") -> None:
        """Replace the ASK responder, e.g. with the shared approval broker.

        The runner installs the session broker here so every ASK flows through
        one audited path; a caller-supplied interactive handler is re-expressed
        as a broker answerer rather than bypassing it.
        """
        self._approval_handler = handler

    def check_tool(self, tool_name: str) -> PermissionDecision:
        if tool_name in self._tool_rules:
            return _policy_decision(PermissionDecision(self._tool_rules[tool_name]), "tool-rule", self._mode)
        decision = (PermissionDecision.DENY
                    if self._mode == "readonly" and tool_name in READONLY_DENIED_TOOLS
                    else PermissionDecision.ALLOW)
        return _policy_decision(decision, "mode", self._mode)

    @property
    def _workspace_root(self) -> str:
        return _active_workspace.get() or self._configured_workspace_root

    def _match_path_rules(self, path: str, cwd: str | None = None) -> PermissionDecision | None:
        if not self._deny_paths and not self._ask_paths:
            return None
        relative_forms, all_forms = path_forms(path, self._workspace_root, cwd)

        def matches(pattern: str) -> bool:
            patterns = path_patterns(pattern)
            # Relative rules screen workspace contents, never their ancestors.
            candidates = all_forms if os.path.isabs(pattern) else relative_forms
            names = {Path(form).name for form in candidates}
            return bool(names & patterns) or any(fnmatch.fnmatchcase(form, rule)
                                                for form in candidates for rule in patterns)

        for index, pattern in enumerate(self._deny_paths):
            if matches(pattern):
                return _policy_decision(PermissionDecision.DENY, f"path-rule:deny:{index}", self._mode)
        for index, pattern in enumerate(self._ask_paths):
            if matches(pattern):
                return _policy_decision(PermissionDecision.ASK, f"path-rule:ask:{index}", self._mode)
        return None

    def check_path(self, path: str, operation: str, *, cwd: str | None = None) -> PermissionDecision:
        if self._mode in ("auto", "yolo"):
            return _policy_decision(PermissionDecision.ALLOW, "mode", self._mode)
        rule = self._match_path_rules(path, cwd)
        if rule:
            return rule
        if self._mode == "readonly" and operation in ("write", "patch"):
            return _policy_decision(PermissionDecision.DENY, "mode", self._mode)
        return _policy_decision(PermissionDecision.ALLOW, "mode", self._mode)

    def _check_paths(self, paths: list[str], operation: str, *, cwd: str | None = None) -> PermissionDecision:
        """Strictest ``check_path`` decision across several paths (ALLOW if none)."""
        decision = PermissionDecision.ALLOW
        for path in paths:
            if path:
                decision = _strictest(decision, self.check_path(path, operation, cwd=cwd))
        return decision

    def check_command(self, command: str) -> PermissionDecision:
        if self._mode in ("auto", "yolo"):
            return _policy_decision(PermissionDecision.ALLOW, "mode", self._mode)
        if self._mode == "readonly":
            # Reads are permitted; anything else is denied. Blanket-denying every
            # command made `readonly` unusable rather than safe: `plan`, `explore`
            # and `reviewer` all grant `bash`, so the tool they are built around
            # could never run, and the completion gate re-runs the agent's own
            # verification commands — which were denied too. The observed result was
            # an `explore` subagent spending all 50 turns on "permission issues with
            # verification commands" and failing with the answer already in hand.
            #
            # `is_side_effect_free` is the same fail-closed, quote-aware allowlist
            # the gate uses to decide what may run concurrently: an inspection
            # command with no redirect, no backgrounding, no substitution and no
            # sudo. Every interpreter, build tool and workspace script is
            # unrecognised and therefore denied, so `python x.py` and `echo x > f`
            # stay refused exactly as before.
            from garuda.core.evidence import is_side_effect_free

            return _policy_decision(
                PermissionDecision.ALLOW if is_side_effect_free(command) else PermissionDecision.DENY,
                "readonly-command", self._mode,
            )
        joined = command.replace("\\\n", "")
        forms = {command, joined}
        # The raw hard refusal is independent of our best-effort comment view.
        if any(_root_removal_decision(text, strip_comments=False) == PermissionDecision.DENY
               for text in forms):
            return _policy_decision(PermissionDecision.DENY, "root-removal", self._mode)
        decision = _strictest(*(_root_removal_decision(text) for text in forms))
        if decision == PermissionDecision.DENY:
            return _policy_decision(PermissionDecision.DENY, "root-removal", self._mode)
        for index, pattern in enumerate(self._deny_bash + DENY_COMMAND_PATTERNS):
            if any(pattern.search(text) for text in forms):
                return _policy_decision(PermissionDecision.DENY, f"command-rule:deny:{index}", self._mode)
        # An allow prefix cannot bypass uncertainty, but approval can resolve it.
        if decision == PermissionDecision.ASK:
            return decision
        if all(self._matches_allow_prefix(text) for text in forms):
            return _policy_decision(PermissionDecision.ALLOW, "command-allow-prefix", self._mode)
        # GNU rm permutes options, so a recursive flag after an operand counts too.
        if any(_has_recursive_rm(text) for text in forms):
            return PermissionDecision.ASK
        # A path, wrapper or substitution must not hide the interpreter (#1085).
        if any(_downloads_into_interpreter(text) for text in forms):
            return PermissionDecision.ASK
        for pattern in self._ask_bash + ASK_COMMAND_PATTERNS:
            if any(pattern.search(text) for text in forms):
                return PermissionDecision.ASK
        return _policy_decision(PermissionDecision.ALLOW, "mode", self._mode)

    def _matches_allow_prefix(self, command: str) -> bool:
        stripped = command.lstrip(SHELL_BLANKS)
        for prefix in self._allow_prefixes:
            if stripped == prefix:
                return True
            if stripped.startswith(prefix) and stripped[len(prefix)] in SHELL_BLANKS:
                # Only fast-path an allow-prefix when the remainder is plain args.
                # A chained/redirected/substituted tail (git status && curl … | bash)
                # must fall through to the deny/ask patterns instead of being allowed.
                if not _SHELL_CHAIN_RE.search(stripped[len(prefix):]):
                    return True
        return False

    def decide(self, tool_name: str, arguments: dict) -> tuple[PermissionDecision, str | None]:
        """Pure policy decision for one call, before any approval prompt.

        Returns the decision and, for a DENY, the reason. Kept separate from
        :meth:`evaluate_tool_call` so a delegated engine can combine several
        policies into one decision and ask at most once.
        """
        if tool_name == BROWSER_TOOL:
            return self._decide_browser(arguments)
        if tool_name in {"debug_launch", "debug_control", "debug_variables"} and self._mode == "readonly":
            return PermissionDecision.DENY, f"Permission denied for {tool_name}: runs code"
        tool_decision = self.check_tool(tool_name)
        if tool_decision == PermissionDecision.DENY:
            return PermissionDecision.DENY, f"Permission denied for tool: {tool_name}"
        malformed = _malformed_argument(tool_name, arguments)
        if malformed:
            _policy_decision(PermissionDecision.DENY, "malformed-argument", self._mode)
            return PermissionDecision.DENY, f"Permission denied for {tool_name}: {malformed}"

        # A tool-level rule (e.g. tool_rules={"bash": "ask"}) and the command/path
        # screen are combined with the STRICTER winning — the command screen must
        # never silently downgrade a configured tool-level ASK to ALLOW.
        detail_decision = PermissionDecision.ALLOW
        if tool_name == "debug_launch":
            program, args = arguments.get("program"), arguments.get("args", [])
            if (not isinstance(program, str) or not program or not isinstance(args, list)
                    or any(not isinstance(a, str) for a in args)):
                return PermissionDecision.DENY, "Invalid Python debug launch"
            # Build the command from the argv actually launched; caller-supplied
            # command text cannot disguise an interpreter behind a read command.
            command = shlex.join([sys.executable, program, *args])
            detail_decision, _ = self.decide("bash", {"command": command})
        elif tool_name in COMMAND_TOOLS:
            command = arguments.get(COMMAND_TOOLS[tool_name], "") or ""
            # Both screens apply: the regex screen catches dangerous *commands*,
            # the path screen catches dangerous *operands* (`cat .env`).
            detail_decision = _strictest(
                self.check_command(command),
                self._check_paths(command_path_tokens(command), "read", cwd=arguments.get("cwd")),
                self.check_path(str(arguments.get("cwd") or ""), "read"),
            )
            # Framed commands reach the pane single-quoted inside `eval`, so no
            # pane setting can expand `!`. Raw keys go to whatever is running.
            raw_keys = not bool(arguments.get("marker_polling", True))
            if (tool_name == "tmux_exec" and raw_keys and self._mode not in {"auto", "yolo"}
                    and has_history_reference(command)):
                detail_decision = _strictest(detail_decision, PermissionDecision.ASK)
        elif tool_name in SEARCH_TOOLS:
            detail_decision = self._check_paths(
                [str(arguments.get(arg)) for arg in SEARCH_TOOLS[tool_name] if arguments.get(arg)],
                "read",
            )
        elif tool_name in WRITE_TOOLS | READ_TOOLS:
            operation = "write" if tool_name in WRITE_TOOLS else "read"
            detail_decision = self.check_path(arguments.get("path", ""), operation)
        decision = _strictest(tool_decision, detail_decision)
        if decision == PermissionDecision.DENY:
            return decision, f"Permission denied for {tool_name}"
        return decision, None

    def _decide_browser(self, arguments: dict) -> tuple[PermissionDecision, str | None]:
        """The browser tool's read/act split, inside this engine (#979).

        - An unknown action is denied in every mode.
        - ``readonly`` is a ceiling: act actions are denied even when a tool rule
          allows them, as a ``write_file: allow`` rule cannot write in readonly.
        - ``tool_rules`` ``browser:<action>`` (or else ``browser``) decides next,
          in any mode, so a rule can allow ``click`` under ``smart`` or deny
          ``evaluate`` under ``yolo``.
        - Otherwise read actions are allowed; act actions ask, except under
          ``auto``/``yolo`` where they are allowed like every other tool. An ask
          with nobody to answer is a refusal, as for every other tool.
        - ``upload`` files are also screened by ``path_rules`` as reads.
        """
        action = arguments.get("action")
        if action not in BROWSER_ACTIONS:
            _policy_decision(PermissionDecision.DENY, "browser-action", self._mode)
            return PermissionDecision.DENY, f"Permission denied for browser: unknown action {action!r}"
        act = action in BROWSER_ACT_ACTIONS
        if act and self._mode == "readonly":
            _policy_decision(PermissionDecision.DENY, "mode", self._mode)
            return PermissionDecision.DENY, (
                f"Permission denied for browser action {action}: readonly allows read actions only")
        rule = self._tool_rules.get(f"{BROWSER_TOOL}:{action}", self._tool_rules.get(BROWSER_TOOL))
        if rule is not None:
            decision = _policy_decision(PermissionDecision(rule), "tool-rule", self._mode)
        elif act and self._mode not in ("auto", "yolo"):
            decision = _policy_decision(PermissionDecision.ASK, "browser-act", self._mode)
        else:
            decision = _policy_decision(PermissionDecision.ALLOW, "mode", self._mode)
        if action == "upload":
            files = arguments.get("files")
            paths = [str(f) for f in files] if isinstance(files, list) else []
            decision = _strictest(decision, self._check_paths(paths, "read"))
        if decision == PermissionDecision.DENY:
            return decision, f"Permission denied for browser action {action}"
        return decision, None

    async def evaluate_tool_call(self, tool_name: str, arguments: dict) -> tuple[bool, str | None]:
        return await _evaluate_tool(self, tool_name, arguments)

    def decide_acceptance(self, arguments: dict) -> tuple[PermissionDecision, str | None]:
        """Explicit check ceilings retain deny/ask rules even in auto tool mode."""
        malformed = _malformed_argument("bash", arguments)
        if malformed:
            _policy_decision(PermissionDecision.DENY, "malformed-argument", self._mode)
            return PermissionDecision.DENY, f"Permission denied for bash: {malformed}"
        decision, reason = self.decide("bash", arguments)
        command = arguments.get("command") or ""
        declared = PermissionDecision.ALLOW
        if any(rule.search(command) for rule in self._deny_bash):
            declared = PermissionDecision.DENY
        elif any(rule.search(command) for rule in self._ask_bash):
            declared = PermissionDecision.ASK
        cwd = arguments.get("cwd") or ""
        decision = _strictest(decision, declared, self.check_path(cwd, "write"))
        decision = _strictest(decision, self._match_path_rules(cwd) or PermissionDecision.ALLOW)
        for path in command_path_tokens(command):
            decision = _strictest(decision, self._match_path_rules(path, cwd) or PermissionDecision.ALLOW)
        return decision, reason or ("Check permission ceiling refused" if decision == PermissionDecision.DENY else None)

    async def evaluate_acceptance(self, arguments: dict) -> tuple[bool, str | None]:
        decision, reason = self.decide_acceptance(arguments)
        return await _resolve_decision(decision, reason, "bash", arguments, self._approval_handler)


async def _resolve_decision(
    decision: PermissionDecision,
    reason: str | None,
    tool_name: str,
    arguments: dict,
    handler: ApprovalHandler | None,
) -> tuple[bool, str | None]:
    """Turn a policy decision into allowed/denied, asking ``handler`` for an ASK."""
    if decision == PermissionDecision.DENY:
        return False, reason or f"Permission denied for {tool_name}"
    if decision == PermissionDecision.ASK:
        action = f"{tool_name}({arguments})"
        if handler is None:
            return False, f"Approval required but no handler configured: {action}"
        approved = await handler(action)
        if not approved:
            return False, f"User denied: {action}"
    return True, None


# Nominal order of the modes, used only to *report* a delegated run's posture.
# Authorization never relies on it: rules can ask or deny independently of mode.
_MODE_ORDER = ("readonly", "smart", "auto", "yolo")


def _strictest_mode(*modes: str) -> str:
    ranked = [m for m in modes if m in _MODE_ORDER]
    if not ranked:
        return modes[0] if modes else "smart"
    return min(ranked, key=_MODE_ORDER.index)


class DelegatedPermissionEngine:
    """A delegated run's policy: its own profile, capped by every ancestor.

    Each call is decided by the child's engine and by the parent's effective
    engine (which may itself be delegated, so the root ceiling holds at any
    depth). The strictest decision wins — DENY > ASK > ALLOW — and an ASK is put
    to the *parent's* installed approval handler exactly once. Allow-prefix rules
    are never merged: a parent ASK still asks even when the child's own rules
    would fast-path the command.
    """

    def __init__(self, child: PermissionEngine, parent):
        self._child = child
        self._parent = parent
        self._handler_override: ApprovalHandler | None = None
        self._approval_broker = None

    @property
    def approval_broker(self):
        return self._approval_broker or getattr(self._parent, "approval_broker", None)

    @approval_broker.setter
    def approval_broker(self, broker) -> None:
        self._approval_broker = broker

    @property
    def child(self) -> PermissionEngine:
        return self._child

    @property
    def parent(self):
        return self._parent

    def snapshot_policy(self) -> dict:
        return {"version": 1, "child": self._child.snapshot_policy(),
                "parent": self._parent.snapshot_policy()}

    def decide_acceptance(self, arguments: dict) -> tuple[PermissionDecision, str | None]:
        child, child_reason = self._child.decide_acceptance(arguments)
        parent, parent_reason = self._parent.decide_acceptance(arguments)
        return _strictest(child, parent), parent_reason or child_reason

    async def evaluate_acceptance(self, arguments: dict) -> tuple[bool, str | None]:
        decision, reason = self.decide_acceptance(arguments)
        return await _resolve_decision(decision, reason, "bash", arguments, self.approval_handler)

    @property
    def mode(self) -> str:
        return _strictest_mode(self._child.mode, self._parent.mode)

    @property
    def approval_handler(self) -> ApprovalHandler | None:
        # Read live, so an ancestor's broker installed after construction is used.
        return self._handler_override or self._parent.approval_handler

    def install_approval_handler(self, handler: ApprovalHandler | None) -> None:
        self._handler_override = handler

    def check_tool(self, tool_name: str) -> PermissionDecision:
        return _strictest(self._parent.check_tool(tool_name), self._child.check_tool(tool_name))

    def check_path(self, path: str, operation: str, *, cwd: str | None = None) -> PermissionDecision:
        return _strictest(
            self._parent.check_path(path, operation, cwd=cwd), self._child.check_path(path, operation, cwd=cwd)
        )

    def check_command(self, command: str) -> PermissionDecision:
        return _strictest(
            self._parent.check_command(command), self._child.check_command(command)
        )

    def decide(self, tool_name: str, arguments: dict) -> tuple[PermissionDecision, str | None]:
        parent_decision, parent_reason = self._parent.decide(tool_name, arguments)
        child_decision, child_reason = self._child.decide(tool_name, arguments)
        decision = _strictest(parent_decision, child_decision)
        if decision != PermissionDecision.DENY:
            return decision, None
        if parent_decision == PermissionDecision.DENY:
            return decision, f"{parent_reason} (parent run ceiling)"
        return decision, child_reason

    async def evaluate_tool_call(self, tool_name: str, arguments: dict) -> tuple[bool, str | None]:
        return await _evaluate_tool(self, tool_name, arguments)
