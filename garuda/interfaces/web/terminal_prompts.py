"""What a vendor's login command is asking, read from the text on its terminal.

``runtime_login`` runs the command and turns its output into a screen of plain text; this
module says which question that screen ends with, so the page can offer buttons instead of
asking someone to use arrow keys:

* ``choice``: a menu. Either boxed (``@clack/prompts``: ``◆ title``, ``● ○`` options, a
  closing ``└``), answered with arrow keys, or a numbered list ending in
  ``Enter number (1-N)``, answered with the number;
* ``text``: one line, such as a code from the sign-in page;
* ``secret``: one line that is an API key or a password. The page never takes one;
* ``unsupported``: a menu with several answers, which needs a real terminal.

Pure text in, a small dict out. Nothing here reads, stores or recognises a credential.
"""

from __future__ import annotations

import re
from typing import Any

CHOICE, TEXT, SECRET, UNSUPPORTED = "choice", "text", "secret", "unsupported"

#: The command's last line reads as a question for the user.
_QUESTION = re.compile(r"(?i)(?:[:>?]\s*$|\bpaste\b|\benter\b|\bpress\b|\btype\b)")
#: A question whose answer is a long-lived secret, not a one-time code.
_SECRET = re.compile(r"(?i)\bapi[ _-]?key\b|(?<!any )\bkey\s*[:>?]?\s*$|\bpassword\b|\bpassphrase\b|\bsecret\b"
                     r"|\b(?:access|api|auth|bearer|personal access|refresh)[ _-]?token\b"
                     r"|[A-Z0-9]_(?:KEY|TOKEN|SECRET|PASSWORD)\b")
_TITLE = re.compile(r"^[◆▲]\s+(\S.*)$")
_OPTION = re.compile(r"^[│|]\s+([●○])\s+(\S.*)$")
_INLINE = re.compile(r"([●○])\s+([^●○/]+?)\s*(?=/|$)")
_CHECKBOX = re.compile(r"^[│|]\s+[◻◼☐☑]\s")
_SEARCH = re.compile(r"^[│|]\s+Search:")
_MORE = re.compile(r"^[│|]\s+(?:\.\.\.|…)$")
_NUMBER_ASK = re.compile(r"(?i)\benter (?:a |the )?number\s*\(1-(\d{1,3})\)\s*:?\s*$")
_NUMBERED = re.compile(r"^\s*(\d{1,3})[.)]\s+(\S.*)$")


def _boxed(lines: list[str]) -> dict[str, Any] | None:
    """The open prompt of a boxed screen: it ends with ``└`` under a ``◆`` title."""
    if not lines[-1].startswith("└"):
        return None
    at = next((i for i in range(len(lines) - 1, -1, -1) if _TITLE.match(lines[i])), None)
    if at is None:
        return None
    body = lines[at + 1:-1]
    # A finished line under the title (``◇``, ``●`` at the edge) means nothing is asked now.
    if not body or any(not line.startswith(("│", "|")) for line in body):
        return None
    prompt: dict[str, Any] = {"title": _TITLE.match(lines[at]).group(1).strip(), "options": [],
                              "active": None, "keys": "arrows"}
    if any(_CHECKBOX.match(line) for line in body):
        return {**prompt, "kind": UNSUPPORTED}
    for line in body:
        inline = _INLINE.findall(line) if "/" in line else []
        single = _OPTION.match(line)
        found = inline if len(inline) > 1 else [single.groups()] if single else []
        for mark, label in found:
            if mark == "●":
                prompt["active"] = len(prompt["options"])
            prompt["options"].append(label.strip())
    search = any(_SEARCH.match(line) for line in body)
    if prompt["options"] or search:
        return {**prompt, "kind": CHOICE, "search": search,
                "more": any(_MORE.match(line) for line in body)}
    note = lines[-1][1:].strip()  # what the last answer got wrong, in the command's own words
    return {**prompt, "kind": SECRET if _SECRET.search(prompt["title"]) else TEXT,
            **({"note": note} if note else {})}


def _numbered(lines: list[str]) -> dict[str, Any] | None:
    ask = _NUMBER_ASK.search(lines[-1])
    if ask is None:
        return None
    count, options, title = int(ask.group(1)), [], ""
    for line in reversed(lines[:-1]):
        row = _NUMBERED.match(line)
        if row is None:
            title = line.strip()
            break
        options.insert(0, (int(row.group(1)), row.group(2).strip()))
    if [n for n, _ in options] != list(range(1, count + 1)):
        return None  # part of the list is not on the screen: answered as text
    return {"kind": CHOICE, "title": title.rstrip(":") or "Choose one", "active": None,
            "options": [label for _, label in options], "keys": "number", "search": False,
            "more": False}


def prompt_in(text: str) -> dict[str, Any] | None:
    """The question ``text`` ends with, or ``None`` when it does not end with one."""
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    found = _boxed(lines) or _numbered(lines)
    if found is not None:
        return found
    if lines[-1].startswith("└") or not _QUESTION.search(lines[-1]):
        return None
    title = lines[-1].strip()
    return {"kind": SECRET if _SECRET.search(title) else TEXT, "title": title, "options": [],
            "active": None, "keys": "text"}
