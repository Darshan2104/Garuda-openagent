"""Readable human rendering of nested read-model values.

``sessions show`` and ``starter result`` print records whose values are often
dicts and lists. Their ``--json`` output stays exact; the human form renders
nesting as indented ``key: value`` lines instead of Python reprs.
"""

from __future__ import annotations

from collections.abc import Mapping


def visible(text: str) -> str:
    """Recorded text for a terminal: escape and control characters are shown as
    ``\\xNN`` rather than sent raw, so stored agent or user text can neither
    restyle, retitle or clear the terminal nor hide part of itself; newlines and
    tabs are kept."""
    return "".join(ch if ch.isprintable() or ch in "\n\t"
                   else f"\\x{ord(ch):02x}" if ord(ch) < 0x100 else f"\\u{ord(ch):04x}"
                   for ch in text)


def _scalar(value) -> str:
    return visible(str(value))


def _is_scalar(value) -> bool:
    return not isinstance(value, (Mapping, list, tuple))


def _text(value, pad: str) -> str:
    """A scalar; continuation lines of a multi-line string stay under their key."""
    text = _scalar(value)
    if pad and "\n" in text:
        text = text.rstrip("\n").replace("\n", "\n" + pad + "  ")
    return text


def field_lines(key, value, indent: int = 0) -> list[str]:
    """``key: value`` lines; mappings and lists nest by two spaces per level."""
    pad = "  " * indent
    key = visible(str(key))
    if isinstance(value, Mapping):
        if not value:
            return [f"{pad}{key}: {{}}"]
        lines = [f"{pad}{key}:"]
        for name, item in value.items():
            lines += field_lines(name, item, indent + 1)
        return lines
    if isinstance(value, (list, tuple)):
        if not value:
            return [f"{pad}{key}: []"]
        if all(_is_scalar(item) and "\n" not in _scalar(item) for item in value):
            return [f"{pad}{key}: " + ", ".join(_scalar(item) for item in value)]
        lines = [f"{pad}{key}:"]
        for item in value:
            lines += _item_lines(item, indent + 1)
        return lines
    return [f"{pad}{key}: {_text(value, pad)}"]


def _item_lines(item, indent: int) -> list[str]:
    """One list element as a ``- `` entry at ``indent``."""
    pad = "  " * indent
    if isinstance(item, Mapping) and item:
        body = [line for name, value in item.items() for line in field_lines(name, value, indent + 1)]
        body[0] = f"{pad}- " + body[0][len(pad) + 2 :]
        return body
    if isinstance(item, (list, tuple)) and item:
        body = [line for value in item for line in _item_lines(value, indent + 1)]
        body[0] = f"{pad}- " + body[0][len(pad) + 2 :]
        return body
    if isinstance(item, Mapping):
        return [f"{pad}- {{}}"]
    if isinstance(item, (list, tuple)):
        return [f"{pad}- []"]
    return [f"{pad}- {_text(item, pad)}"]


def render_fields(fields: Mapping) -> str:
    """Every field of ``fields`` as readable lines."""
    return "\n".join(line for key, value in fields.items() for line in field_lines(key, value))
