"""Replay a recorded ACP session over stdio, as the agent (#1277).

Run by file path: ``python replay_agent.py RECORDING REPORT [--allow PATTERN]...``.
Standard library only, so it starts fast and needs no installed Garuda.

``RECORDING`` is the JSON-lines file ``scripts/record_acp_session.py`` writes: a
header, then one ``{"from": "garuda" | "agent", "message": {...}}`` per line. The
replay plays the agent's side in the recorded order and checks that Garuda sends
what it sent then. Something different is never played over: the difference goes to
``REPORT``, and a request gets it as a JSON-RPC error. For anything else the replay
exits, because nothing else can tell Garuda.

``REPORT`` gets one JSON line per event: ``{"received": method}`` for a message that
matched, ``{"mismatch": text}``, ``{"allowed": pattern}`` for a difference ``--allow``
accepted, and ``{"complete": true}`` once every message Garuda sent then came again.

Order is kept by position, not by time, with two rules that take races out:

- After the agent asks something, Garuda's answer is awaited before the agent sends
  more, even if the agent said more in the meantime when it was recorded.
- After a turn's answer or a ``session/cancel`` the agent's later frames are held for
  ``HOLD_SEC``. Garuda is done with the turn there and normally stops the agent, so
  they would otherwise arrive or not by chance.
"""

from __future__ import annotations

import fnmatch
import json
import os
import select
import signal
import sys
from collections.abc import Iterator
from typing import Any

HOLD_SEC = 2.0
_MISMATCH_CODE = -32090


def differences(recorded: Any, now: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """``(dotted path, text)`` for each place two JSON values differ."""
    if isinstance(recorded, dict) and isinstance(now, dict):
        for key in sorted({*recorded, *now}):
            where = f"{path}.{key}" if path else str(key)
            if key not in now:
                yield where, f"missing now, was {_short(recorded[key])}"
            elif key not in recorded:
                yield where, f"new: {_short(now[key])}"
            else:
                yield from differences(recorded[key], now[key], where)
    elif isinstance(recorded, list) and isinstance(now, list):
        if len(recorded) != len(now):
            yield path, f"had {len(recorded)} items, now {len(now)}"
        for index, (old, new) in enumerate(zip(recorded, now, strict=False)):
            found = list(differences(old, new, f"{path}.{index}" if path else str(index)))
            yield from found
            if found and len(recorded) != len(now):
                return  # one item too many or too few shifts all the later ones
    elif type(recorded) is not type(now) or recorded != now:
        yield path, f"was {_short(recorded)}, now {_short(now)}"


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 200 else text[:200] + "..."


def play_order(frames: list[dict]) -> list[dict]:
    """The frames with each answer to an agent request moved right behind it, unless
    Garuda sent something else first (then the recorded order is what matters)."""
    order = list(frames)
    index = 0
    while index < len(order):
        message = order[index]["message"]
        if order[index]["from"] == "agent" and "method" in message and "id" in message:
            for later in range(index + 1, len(order)):
                if order[later]["from"] == "garuda":
                    answer = order[later]["message"]
                    if "method" not in answer and answer.get("id") == message["id"]:
                        order.insert(index + 1, order.pop(later))
                    break
        index += 1
    return order


class _Replay:
    def __init__(self, frames: list[dict], report: str, allow: list[str]):
        self._frames = play_order(frames)
        self._report_path = report
        self._allow = allow
        self._buffer = b""
        self._eof = False
        self._stopping = False
        self._ids: dict[Any, Any] = {}  # a recorded request id -> the id Garuda used now
        # SIGTERM may land while Garuda's last message is still in the pipe, so it
        # only wakes the read loop, which then reads what is there and ends.
        self._wake_read, self._wake_write = os.pipe()
        signal.signal(signal.SIGTERM, self._on_term)

    def _on_term(self, *_args) -> None:
        self._stopping = True
        os.write(self._wake_write, b"x")

    def _report(self, record: dict) -> None:
        with open(self._report_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _send(self, message: dict) -> None:
        if self._stopping:
            return
        body = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            sys.stdout.buffer.write(body.encode())
            sys.stdout.buffer.flush()
        except BrokenPipeError:
            self._stopping = True

    def _fill(self, timeout: float | None) -> bool:
        """Read until one whole line is buffered. False on a timeout or the end."""
        while b"\n" not in self._buffer and not self._eof:
            ready, _, _ = select.select([0, self._wake_read], [], [],
                                        0 if self._stopping else timeout)
            if 0 in ready:
                chunk = os.read(0, 65536)
                self._eof = not chunk
                self._buffer += chunk
            elif not ready:
                return False
            else:
                os.read(self._wake_read, 64)
        return b"\n" in self._buffer

    def _receive(self) -> dict | None:
        if not self._fill(None):
            return None
        line, self._buffer = self._buffer.split(b"\n", 1)
        return json.loads(line)

    def _expect(self, number: int, recorded: dict) -> bool:
        """Take Garuda's next message and compare it with the recorded one."""
        now = self._receive()
        if now is None:
            return False
        name = _name(now)
        found = []
        # Garuda numbers its own requests; an answer must name the agent's request.
        mine = "method" in recorded and "method" in now
        for path, text in differences(_without_id(recorded) if mine else recorded,
                                      _without_id(now) if mine else now):
            where = f"{name}.{path}"
            pattern = next((p for p in self._allow if fnmatch.fnmatchcase(where, p)), None)
            if pattern is None:
                found.append(f"{where}: {text}")
            else:
                self._report({"allowed": pattern})
        if mine and ("id" in recorded) != ("id" in now):
            found.append(f"{name}: a request became a notification, or the reverse")
        if found:
            self._refuse(now, f"Garuda sent something different at frame {number} "
                              f"({_name(recorded)}): " + "; ".join(found[:10]))
            return False
        if mine and "id" in now:
            self._ids[recorded["id"]] = now["id"]
        self._report({"received": name})
        return True

    def _refuse(self, message: dict, text: str) -> None:
        self._report({"mismatch": text})
        if "method" not in message or "id" not in message:
            # No answer can carry this, so end instead of leaving Garuda waiting.
            sys.stderr.write(f"replay: {text}\n")
            raise SystemExit(1)
        self._send({"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": _MISMATCH_CODE, "message": f"replay: {text}"}})

    def run(self) -> None:
        matched, hold = True, False
        for number, frame in enumerate(self._frames, start=1):
            message = frame["message"]
            if frame["from"] == "garuda":
                matched = self._expect(number, message)
                if not matched:
                    break
                hold = message.get("method") == "session/cancel"
                continue
            if hold:
                self._fill(HOLD_SEC)
                hold = False
            if "method" not in message and message.get("id") in self._ids:
                hold = self._answers_prompt(message["id"])
                message = {**message, "id": self._ids[message["id"]]}
            self._send(message)
        if matched:
            self._report({"complete": True})
        while (extra := self._receive()) is not None:
            if matched:
                self._refuse(extra, f"Garuda sent {_name(extra)} after the recording ended")
            elif "method" in extra and "id" in extra:
                self._send({"jsonrpc": "2.0", "id": extra["id"], "error": {
                    "code": _MISMATCH_CODE, "message": "replay: stopped at an earlier difference"}})

    def _answers_prompt(self, call_id: Any) -> bool:
        return any(f["from"] == "garuda" and f["message"].get("id") == call_id
                   and f["message"].get("method") == "session/prompt" for f in self._frames)


def _without_id(message: dict) -> dict:
    return {key: value for key, value in message.items() if key != "id"}


def _name(message: dict) -> str:
    return str(message.get("method") or "answer")


def read_recording(path: str) -> tuple[dict, list[dict]]:
    """``(header, frames)`` of a recording file."""
    with open(path, encoding="utf-8") as handle:
        header, *frames = [json.loads(line) for line in handle if line.strip()]
    return header, frames


def main(argv: list[str]) -> int:
    recording, report, *rest = argv
    if rest[::2] != ["--allow"] * (len(rest) // 2) or len(rest) % 2:
        raise SystemExit("usage: replay_agent.py RECORDING REPORT [--allow PATTERN]...")
    _header, frames = read_recording(recording)
    _Replay(frames, report, rest[1::2]).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
