#!/usr/bin/env python3
"""A deterministic fake ACP agent for the GitHub Action self-test.

No model, no network, no secrets, standard library only: Garuda launches its
harnesses with only PATH, HOME, USER and LANG, so this script imports nothing
from Garuda and runs under any ``python3`` on PATH.

It speaks the ACP v1 subset Garuda uses (``initialize``, ``session/new``,
``session/set_mode``, ``session/prompt``, ``session/cancel``) as
newline-delimited JSON over stdio, and answers every artifact block a prompt
asks for (``<garuda-artifact type="KIND">``):

- ``plan``: a fixed plan;
- ``patch``: first fixes the off-by-one in ``calc.py`` in the session's
  working directory (the fixture project in ``project/``), so the fixture's
  check passes, then describes the change;
- ``review``: ``verdict: approve`` with no findings;
- anything else: a one-line note.

``--role NAME`` only labels the answers; what the agent does depends on the
blocks it is asked for.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

MODES = ("ask", "edit")
MARKER = '<garuda-artifact type="'
#: The fixture's bug and its fix (``project/calc.py``).
BUG = "range(1, n)"
FIX = "range(1, n + 1)"


def send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def result(call_id, value) -> None:
    send({"jsonrpc": "2.0", "id": call_id, "result": value})


def error(call_id, message: str) -> None:
    send({"jsonrpc": "2.0", "id": call_id, "error": {"code": -32602, "message": message}})


def say(session_id: str, text: str) -> None:
    send({"jsonrpc": "2.0", "method": "session/update",
          "params": {"sessionId": session_id,
                     "update": {"sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": text}}}})


def prompt_text(prompt) -> str:
    if isinstance(prompt, str):
        return prompt
    if isinstance(prompt, list):
        return "\n".join(b.get("text", "") for b in prompt
                         if isinstance(b, dict) and b.get("type") == "text")
    return ""


def requested_kinds(text: str) -> list[str]:
    kinds = []
    for chunk in text.split(MARKER)[1:]:
        kind, _, rest = chunk.partition('">')
        if kind.isalpha() and rest.startswith("\n...your") and kind not in kinds:
            kinds.append(kind)
    return kinds


def fix_bug(cwd: str) -> str:
    target = Path(cwd) / "calc.py"
    if not target.is_file():
        return f"calc.py not found in {cwd}; nothing changed."
    source = target.read_text(encoding="utf-8")
    if BUG not in source:
        return "calc.py already includes n in the sum; nothing changed."
    target.write_text(source.replace(BUG, FIX), encoding="utf-8")
    return f"Changed `{BUG}` to `{FIX}` in calc.py, so total(n) includes n."


def body(kind: str, role: str, cwd: str) -> str:
    if kind == "plan":
        return ("1. In calc.py, total(n) sums range(1, n), which leaves n out.\n"
                "2. Make the range end at n + 1.\n"
                "3. The tests in check_calc.py then pass.")
    if kind == "patch":
        return fix_bug(cwd)
    if kind == "review":
        return "verdict: approve\nfindings:"
    return f"{kind} from the self-test {role}."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--role", default="agent")
    args = parser.parse_args(argv)
    sessions: dict[str, dict] = {}
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError:
            continue
        method, call_id = request.get("method", ""), request.get("id")
        params = request.get("params") or {}
        if method == "initialize":
            result(call_id, {"protocolVersion": 1, "agentCapabilities": {},
                             "agentInfo": {"name": "garuda-selftest-acp", "version": "1"}})
        elif method == "session/new":
            session_id = f"selftest-{args.role}-{len(sessions) + 1}"
            sessions[session_id] = {"cwd": str(params.get("cwd") or "."), "mode": "ask"}
            result(call_id, {"sessionId": session_id, "modes": {
                "currentModeId": "ask",
                "availableModes": [{"id": m, "name": m} for m in MODES]}})
        elif method == "session/set_mode":
            session = sessions.get(params.get("sessionId", ""))
            if session is None or params.get("modeId") not in MODES:
                error(call_id, "unknown session or mode")
                continue
            session["mode"] = params["modeId"]
            result(call_id, {})
        elif method == "session/prompt":
            session_id = params.get("sessionId", "")
            session = sessions.get(session_id)
            if session is None:
                error(call_id, "unknown session")
                continue
            text = prompt_text(params.get("prompt"))
            blocks = [f'<garuda-artifact type="{kind}">\n{body(kind, args.role, session["cwd"])}'
                      "\n</garuda-artifact>" for kind in requested_kinds(text)]
            say(session_id, "done.\n" + "\n".join(blocks))
            result(call_id, {"stopReason": "end_turn"})
        elif method == "session/cancel":
            pass  # a notification; no turn runs in the background
        elif call_id is not None:
            send({"jsonrpc": "2.0", "id": call_id,
                  "error": {"code": -32601, "message": f"method not found: {method}"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
