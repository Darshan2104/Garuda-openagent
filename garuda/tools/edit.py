import re
from dataclasses import dataclass

from garuda.tools.protocol import ToolContext, ToolEffect
from garuda.tools.source_version import (
    contract_option,
    precondition_error,
    version_token,
    versioned_reads,
)
from garuda.types import ToolResult
from garuda.workspace.protocol import Environment, WorkspaceAccessDenied

_SNIPPET_CONTEXT_LINES = 2


class UndecodableText(ValueError):
    """The file is not UTF-8, so an in-place text edit would corrupt it."""

    def __init__(self, path: str):
        super().__init__(
            f"Cannot edit {path}: it is not valid UTF-8 text, and writing the edit back "
            "would replace every byte that could not be decoded. Change it with bash "
            "using a tool that keeps its encoding (for example `sed`, or Python opening "
            "it with the file's real encoding).")


async def read_editable_text(env: Environment, path: str) -> str:
    """Read ``path`` for an in-place edit, refusing text that is not UTF-8.

    Some backends (docker, remote, container) decode with ``errors="replace"``;
    writing that text back would silently rewrite the undecodable bytes as
    U+FFFD. A replacement character in the text is checked against the raw
    bytes, so a file that really contains U+FFFD still edits.
    """
    try:
        content = await env.read_file(path)
    except UnicodeDecodeError as exc:
        raise UndecodableText(path) from exc
    if "�" in content:
        try:
            (await env.read_bytes(path)).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UndecodableText(path) from exc
    return content

# A read_file line-number prefix: space padding, digits, then a TAB — matches
# ReadFileTool's `f"{i:>{width}}\t{line}"` rendering. Models sometimes paste these
# into old_string verbatim; stripping them recovers the real text. A leading
# `<digits><TAB>` is also ordinary TSV content, so the strip is only trusted when
# the numbers anchor the text at the file lines they name (see
# `_apply_line_number_paste`).
_LINE_NO_PREFIX_RE = re.compile(r"^ *(\d+)\t")


def _normalize_ws(text: str) -> str:
    """Collapse each line to its stripped form for whitespace-insensitive comparison."""
    return "\n".join(line.strip() for line in text.splitlines())


def _normalize_eol(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _leading_ws(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def _dominant_eol(text: str) -> str:
    if "\r\n" in text:
        return "\r\n"
    if "\r" in text:
        return "\r"
    return "\n"


def _strip_line_number_prefixes(text: str) -> str:
    return "\n".join(_LINE_NO_PREFIX_RE.sub("", ln) for ln in text.split("\n"))


def _parse_line_number_paste(old_string: str) -> tuple[int, str] | None:
    """Read ``old_string`` as a pasted read_file rendering.

    Returns ``(first_line_number, text_without_prefixes)`` only when every line
    carries a prefix (a final empty line from a trailing newline excepted) and the
    numbers are consecutive, as read_file prints them; else ``None``.
    """
    lines = old_string.split("\n")
    if len(lines) > 1 and lines[-1] == "":
        body, tail = lines[:-1], [""]
    else:
        body, tail = lines, []
    first: int | None = None
    stripped: list[str] = []
    for index, line in enumerate(body):
        match = _LINE_NO_PREFIX_RE.match(line)
        if match is None:
            return None
        number = int(match.group(1))
        if first is None:
            first = number
        elif number != first + index:
            return None
        stripped.append(line[match.end():])
    text = "\n".join(stripped + tail)
    if first is None or first < 1 or not text.strip():
        return None
    return first, text


def _no_match_hint(content: str, old_string: str) -> str:
    """Explain a likely reason ``old_string`` was not found, when we can spot one.

    The dominant edit failure is a copy that differs only in indentation/whitespace
    or line endings; a bare 'not found' sends the model in circles. Point it at the
    real fix instead.
    """
    if _normalize_eol(old_string) in _normalize_eol(content):
        return " A match exists but line endings differ (the file may use CRLF); read the file and copy its exact bytes."
    normalized = _normalize_ws(old_string)
    if normalized and normalized in _normalize_ws(content):
        return (
            " A near-match exists that differs only in leading/trailing whitespace or indentation. "
            "Re-read the file and copy old_string exactly, including its indentation."
        )
    return " Re-read the file to copy the exact text (whitespace included); it may have changed or never matched."


def _snippet_around(content: str, position: int) -> str:
    """Return a few lines of `content` surrounding character offset `position`.

    Offsets are walked with the real line terminators (``splitlines(keepends=True)``),
    not an assumed one-character newline. A CRLF file advances two characters per
    line, so charging one made the walk fall behind by a character per line and the
    snippet drifted earlier and earlier — on a 200-line CRLF file it pointed several
    lines above the edit. The same walk handles a missing trailing newline, where the
    old arithmetic over-counted the final line by one.
    """
    kept = content.splitlines(keepends=True)
    if not kept:
        return ""
    # A pure deletion at the end of the file puts the first difference at EOF, which
    # is one past the last character; clamp so it resolves to the last line instead
    # of falling through to the loop's default.
    position = max(0, min(position, len(content) - 1))
    offset = 0
    line_index = len(kept) - 1
    for i, line in enumerate(kept):
        if position < offset + len(line):
            line_index = i
            break
        offset += len(line)
    start = max(0, line_index - _SNIPPET_CONTEXT_LINES)
    stop = min(len(kept), line_index + _SNIPPET_CONTEXT_LINES + 1)
    return "\n".join(line.rstrip("\r\n") for line in kept[start:stop])


def _first_diff(before: str, after: str) -> int:
    """Character offset where two strings first differ (len of the shorter if one
    is a prefix of the other). Locates the edit site even when the replacement was
    transformed (re-indented / prefix-stripped) and so isn't found verbatim."""
    limit = min(len(before), len(after))
    for i in range(limit):
        if before[i] != after[i]:
            return i
    return limit


def _ambiguous_error(count: int, path: str) -> str:
    return (
        f"old_string occurs {count} times in {path}. "
        "Add more surrounding context to make it unique, "
        "or set replace_all to true to replace every occurrence."
    )


@dataclass
class EditOutcome:
    """Result of resolving an edit against a file's contents.

    ``updated`` is the new full-file content on success (``None`` on failure);
    ``note`` is non-empty only when a recovery layer (not an exact match) matched,
    so the caller can flag it for the model to verify.
    """

    updated: str | None
    replacements: int
    note: str
    error: str | None

    @property
    def ok(self) -> bool:
        return self.error is None and self.updated is not None


def _apply_literal(
    content: str, needle: str, new_string: str, path: str, replace_all: bool, note: str
) -> EditOutcome | None:
    """Literal substring replacement. Returns an EditOutcome (success, or an
    ambiguous-match error) when ``needle`` is present, else ``None`` so the caller
    falls through to the next recovery layer."""
    count = content.count(needle)
    if count == 0:
        return None
    if count > 1 and not replace_all:
        return EditOutcome(None, 0, "", _ambiguous_error(count, path))
    if replace_all:
        return EditOutcome(content.replace(needle, new_string), count, note, None)
    return EditOutcome(content.replace(needle, new_string, 1), 1, note, None)


def _apply_line_number_paste(
    content: str, old_string: str, new_string: str
) -> EditOutcome | None:
    """Recover a pasted read_file rendering, anchored at the lines it names.

    read_file numbers are absolute and 1-based over ``splitlines()``, so the
    stripped text must start at the beginning of file line ``first``. Text that
    only matches elsewhere (for example a TSV row whose leading number column
    was real data) falls through instead of editing a different line.
    """
    parsed = _parse_line_number_paste(old_string)
    if parsed is None:
        return None
    first, needle = parsed
    kept = content.splitlines(keepends=True)
    if first > len(kept):
        return None
    offset = sum(len(line) for line in kept[: first - 1])
    if not content.startswith(needle, offset):
        return None
    # The model pasted numbers into old_string, so it almost certainly did so in
    # new_string too; strip them so a "NNN<tab>" prefix never reaches the file.
    replacement = _strip_line_number_prefixes(new_string)
    updated = content[:offset] + replacement + content[offset + len(needle):]
    return EditOutcome(
        updated, 1, "matched after stripping read_file line-number prefixes from old_string", None
    )


def _apply_eol_normalized(
    content: str, old_string: str, new_string: str, path: str, replace_all: bool
) -> EditOutcome | None:
    """Recover when old_string matches only after line-ending normalization (the
    file uses CRLF/CR but the model typed LF, or vice versa)."""
    norm_content = _normalize_eol(content)
    norm_old = _normalize_eol(old_string)
    # Nothing to gain if neither side carried a CR — Layer 1 already covered it.
    if norm_content == content and norm_old == old_string:
        return None
    count = norm_content.count(norm_old)
    if count == 0:
        return None
    if count > 1 and not replace_all:
        return EditOutcome(None, 0, "", _ambiguous_error(count, path))
    eol = _dominant_eol(content)
    old_native = norm_old.replace("\n", eol)
    new_native = _normalize_eol(new_string).replace("\n", eol)
    if replace_all:
        reps = content.count(old_native)
        updated = content.replace(old_native, new_native)
    else:
        reps = 1
        updated = content.replace(old_native, new_native, 1)
    # Mixed line endings: the native needle may not appear in the raw bytes. Bail
    # rather than silently write nothing / the wrong thing.
    if reps == 0 or updated == content:
        return None
    return EditOutcome(updated, reps, "matched after normalizing line endings", None)


def _reindent(new_lines: list[str], model_indent: str, file_indent: str) -> list[str] | None:
    """Shift ``new_lines`` from the model's indentation to the file's actual one.

    Returns ``None`` when the shift can't be done safely (a tab/space mismatch),
    so the caller falls back to a clear error instead of writing inconsistent
    indentation.
    """
    if model_indent == file_indent:
        return list(new_lines)
    # Only shift when both indents are spaces-only; mixing tabs makes a column
    # delta meaningless (and a tab-vs-space file should be copied exactly).
    if "\t" in model_indent or "\t" in file_indent:
        return None
    delta = len(file_indent) - len(model_indent)
    shifted: list[str] = []
    for line in new_lines:
        if not line.strip():
            shifted.append(line)  # leave blank lines alone
        elif delta >= 0:
            shifted.append(" " * delta + line)
        else:
            removable = len(line) - len(line.lstrip(" "))
            shifted.append(line[min(removable, -delta):])
    return shifted


def _apply_whitespace_flexible(
    content: str, old_string: str, new_string: str, path: str, replace_all: bool
) -> EditOutcome | None:
    """Recover when old_string matches ignoring per-line indentation/whitespace,
    re-anchoring the replacement to the file's real indentation. Unique-match only
    (never guesses); bails on tab/space mismatches it can't safely re-indent."""
    # Keep each line's own terminator so lines outside the match are written back
    # byte for byte (a mixed-EOL file must not be re-serialized with one ending).
    parts = re.split(r"(\r\n|\r|\n)", content)
    content_lines = parts[0::2]
    terms = parts[1::2] + [""]
    old_lines = _normalize_eol(old_string).split("\n")
    new_lines = _normalize_eol(new_string).split("\n")
    stripped_old = [ln.strip() for ln in old_lines]
    if not any(stripped_old):  # an all-blank old_string can't be anchored
        return None
    window = len(old_lines)
    starts = [
        i
        for i in range(0, len(content_lines) - window + 1)
        if [content_lines[j].strip() for j in range(i, i + window)] == stripped_old
    ]
    if not starts:
        return None
    if len(starts) > 1 and not replace_all:
        return EditOutcome(
            None,
            0,
            "",
            f"a whitespace-insensitive match for old_string occurs {len(starts)} times in "
            f"{path}; add more surrounding context, or set replace_all to true.",
        )
    if replace_all:
        targets = []
        for start in starts:
            if not targets or start >= targets[-1] + window:
                targets.append(start)
    else:
        targets = starts[:1]
    result_lines = list(content_lines)
    result_terms = list(terms)
    model_indent = _leading_ws(old_lines[0])
    for start in sorted(targets, reverse=True):
        file_indent = _leading_ws(content_lines[start])
        reindented = _reindent(new_lines, model_indent, file_indent)
        if reindented is None:
            return None  # unsafe to re-anchor; fall through to a clear error
        # Replacement lines take the matched region's ending; the last one keeps
        # the last matched line's terminator (or its absence at end of file).
        region_eol = next(
            (t for t in reversed(terms[: start + 1]) if t), _dominant_eol(content)
        )
        new_terms = [region_eol] * (len(reindented) - 1) + [terms[start + window - 1]]
        result_lines[start : start + window] = reindented
        result_terms[start : start + window] = new_terms
    return EditOutcome(
        "".join(line + term for line, term in zip(result_lines, result_terms, strict=True)),
        len(targets),
        "matched ignoring indentation; new text re-indented to the file",
        None,
    )


def resolve_edit(
    content: str, old_string: str, new_string: str, path: str, replace_all: bool
) -> EditOutcome:
    """Resolve an edit through layered matching, most-exact first.

    Each layer only accepts a **unique** match (or all matches under replace_all)
    and never guesses on ambiguity — so a recovery can save a wasted retry, but can
    never silently apply the wrong edit. Layers:

    1. exact literal (unchanged fast path)
    2. strip pasted read_file line-number prefixes from old/new, only when the
       numbers are consecutive and the text sits at the file lines they name
    3. line-ending (CRLF/LF) normalization
    4. per-line whitespace/indentation flexibility, re-indented to the file
    """
    outcome = _apply_literal(content, old_string, new_string, path, replace_all, note="")
    if outcome is not None:
        return outcome

    outcome = _apply_line_number_paste(content, old_string, new_string)
    if outcome is not None:
        return outcome

    outcome = _apply_eol_normalized(content, old_string, new_string, path, replace_all)
    if outcome is not None:
        return outcome

    outcome = _apply_whitespace_flexible(content, old_string, new_string, path, replace_all)
    if outcome is not None:
        return outcome

    return EditOutcome(
        None, 0, "", f"old_string not found in {path}.{_no_match_hint(content, old_string)}"
    )


async def _with_version(message: str, ctx, env, path: str, updated: str,
                        metadata: dict | None = None) -> ToolResult:
    """The edit result, carrying the new content's version for a chained edit.

    The token must be what the next read_file reports, so it comes from a re-read:
    a read may translate newlines (``\r\n`` or ``\r`` read back as ``\n``). If the
    re-read fails or shows other content (another writer), the version is unknown.
    """
    if not versioned_reads(ctx) and "\r" not in updated:
        # Legacy contract: the token is metadata only, and with no CR to translate
        # the next read returns exactly what was written; spare the extra read.
        current = updated
    else:
        try:
            current = await env.read_file(path)
        except Exception:  # The edit is written; only its version is unknown.
            current = None
    if current in (updated, _normalize_eol(updated)):
        token = version_token(ctx, env, path, current)
        shown = token
    else:
        token, shown = None, "unknown; read the file again before the next edit"
    if versioned_reads(ctx):
        message += f"\n(version: {shown})"
    return ToolResult(tool_call_id="", content=message,
                      metadata={**(metadata or {}), "source_version": token})


class EditTool:
    effect = ToolEffect.MUTATING
    name = "edit"
    description = (
        "Perform an exact string replacement in an existing file. "
        "old_string must match the file contents exactly (including whitespace) and, "
        "unless replace_all is true, must be unique in the file — include enough "
        "surrounding context to disambiguate. To create a new file, use write_file instead."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "File path relative to workspace or absolute",
            },
            "old_string": {
                "type": "string",
                "description": "Exact text to replace (must exist in the file)",
            },
            "new_string": {
                "type": "string",
                "description": "Text to replace old_string with",
            },
            "replace_all": {
                "type": "boolean",
                "description": "Replace every occurrence of old_string (default false)",
                "default": False,
            },
            "expected_version": {
                "type": "string",
                "description": "The version read_file reported; the edit is refused if the "
                "file changed since (required under the versioned edit contract)",
            },
        },
        "required": ["path", "old_string", "new_string"],
    }
    options_schema = {"contract": contract_option}

    async def execute(
        self,
        arguments: dict,
        env: Environment,
        ctx: ToolContext,
    ) -> ToolResult:
        path = arguments["path"]
        old_string = arguments["old_string"]
        new_string = arguments["new_string"]
        replace_all = bool(arguments.get("replace_all", False))

        if old_string == "":
            return ToolResult(
                tool_call_id="",
                content=(
                    "old_string must be non-empty. To create a file or replace its whole "
                    "contents, use the write_file tool instead."
                ),
                is_error=True,
            )

        if old_string == new_string:
            return ToolResult(
                tool_call_id="",
                content="old_string and new_string are identical — nothing to change.",
                is_error=True,
            )

        try:
            content = await read_editable_text(env, path)
        except UndecodableText as exc:
            return ToolResult(tool_call_id="", content=str(exc), is_error=True)
        except (FileNotFoundError, IsADirectoryError, OSError) as exc:
            return ToolResult(
                tool_call_id="",
                content=(
                    f"Cannot edit {path}: file could not be read ({exc}). "
                    "If you want to create a new file, use the write_file tool instead."
                ),
                is_error=True,
            )

        refusal = precondition_error(arguments, ctx, env, path, content, self.name)
        if refusal:
            return ToolResult(tool_call_id="", content=refusal, is_error=True)

        outcome = resolve_edit(content, old_string, new_string, path, replace_all)
        if not outcome.ok:
            return ToolResult(tool_call_id="", content=outcome.error, is_error=True)

        try:
            await env.write_file(path, outcome.updated)
        except (OSError, UnicodeError) as exc:
            return ToolResult(
                tool_call_id="", content=f"Cannot write {path}: {exc}", is_error=True,
                metadata={"permission_denied": True} if isinstance(exc, WorkspaceAccessDenied) else {},
            )

        snippet = _snippet_around(outcome.updated, _first_diff(content, outcome.updated))
        plural = "s" if outcome.replacements != 1 else ""
        message = f"Edited {path} ({outcome.replacements} replacement{plural})"
        if outcome.note:
            message += f"\n({outcome.note} — verify the snippet below)"
        if snippet:
            message += f"\n\nSnippet of new content:\n{snippet}"
        from garuda.tools.diagnostics import post_edit_report

        metadata = {}
        message += await post_edit_report(env, path, ctx, metadata=metadata, baseline=content)
        return await _with_version(message, ctx, env, path, outcome.updated, metadata)
