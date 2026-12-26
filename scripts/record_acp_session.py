"""Record one short, real ACP turn, so CI can replay it for ever (#1277).

Opt-in and never run by CI: ``record`` sends one real prompt on your own login. It

1. makes a throwaway git repository in a temporary directory;
2. runs one scenario of :mod:`garuda.acp.session_replay` through Garuda's real adapter
   code, with this script between Garuda and the adapter, saving every message in both
   directions in order;
3. checks the turn did what the scenario is for;
4. redacts paths, e-mail addresses, token-shaped text, ids, your account and its
   limits, and the lists of your own commands and of the models your plan offers, and
   **refuses to write** if anything that looks like a secret, your user name, your
   computer's name or a home path is still there;
5. writes ``<out>/<harness>-<adapter version>/<scenario>.jsonl`` and its stored result.

Then read the whole recording yourself before you commit it: a pattern cannot know
what is private. ``update`` runs no harness; it only rewrites stored results.

Usage::

    python scripts/record_acp_session.py record --harness claude --scenario plain-reply \\
        --option model=haiku --option mode=default -- claude-agent-acp
    python scripts/record_acp_session.py update            # every stored result
    python scripts/record_acp_session.py update claude-0.110.1/plain-reply
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

DEFAULT_OUT = ROOT / "tests" / "fixtures" / "acp_sessions"
HOME = "/home/user"
_ID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|\b(?P<prefix>toolu|msg|req|call|item|rs|resp|fc|exec|org|user|acct)[_-](?=\w*\d)[A-Za-z0-9]{12,}")
_HOME_PATH = re.compile(r"/(?:Users|home)/(?!user\b)[^/\s\"']+|/var/folders/|/private/(?:tmp|var)/")
#: Fields that name an account wherever they appear.
_ACCOUNT_KEY = re.compile(r"(?i)(?:organi[sz]ation|org|account|user|workspace)[_-]?(?:id|name|uuid)?"
                          r"|email")
#: Account names that name nobody.
_SHARED_NAMES = frozenset({"root", "user", "runner", "admin", "ubuntu", "localhost"})


# --- between Garuda and the adapter ---------------------------------------------------

def tap(raw: str, command: list[str]) -> int:
    """Run the adapter and copy both directions, each whole line saved before it is
    passed on. The adapter stays in this process group, so Garuda stops both."""
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    lock = threading.Lock()
    with open(raw, "ab") as log:
        def copy(source, target, sender: str) -> None:
            for line in iter(source.readline, b""):
                with lock:
                    log.write(json.dumps({"from": sender, "line": line.decode("utf-8", "replace")})
                              .encode() + b"\n")
                    log.flush()
                try:
                    target.write(line)
                    target.flush()
                except BrokenPipeError:
                    break
            if target is child.stdin:
                target.close()

        threading.Thread(target=copy, args=(sys.stdin.buffer, child.stdin, "garuda"),
                         daemon=True).start()
        copy(child.stdout, sys.stdout.buffer, "agent")
        return child.wait()


# --- redaction ------------------------------------------------------------------------

def _walk(value: Any, change: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [_walk(item, change) for item in value]
    if isinstance(value, dict):
        return {change(key): _walk(item, change) for key, item in value.items()}
    return value


def _drop_personal(value: Any, models: set[str]) -> Any:
    """Replace the fields that describe the person, not the protocol: their account,
    the commands and skills they installed, how much of their plan is used, and the
    models their plan offers (only ``models``, the ones this session used, stay)."""
    if isinstance(value, list):
        return [_drop_personal(item, models) for item in value]
    if not isinstance(value, dict):
        return value
    if str(value.get("method", "")).endswith("auth/status_update"):
        return {**value, "params": _blank(value.get("params"))}
    out = {}
    for key, item in value.items():
        if key == "availableCommands" and isinstance(item, list):
            out[key] = [{"name": "example", "description": "An example command", "input": None}]
        elif key in ("rateLimit", "_claude/rateLimit") and isinstance(item, dict):
            # The fields Garuda reads, with a fixed reset time (2026-11-26 15:00 UTC).
            kept = {k: item[k] for k in ("status", "rateLimitType") if k in item}
            out[key] = {**kept, **({"resetsAt": 1795705200} if "resetsAt" in item else {})}
        elif key == "options" and value.get("id") == "model" and isinstance(item, list):
            out[key] = [choice for choice in item if _model_of(choice) in models]
        elif key == "availableModels" and isinstance(item, list):
            out[key] = [choice for choice in item if _model_of(choice) in models]
        elif _ACCOUNT_KEY.fullmatch(key) and isinstance(item, (str, int)):
            out[key] = f"<{key}>"
        else:
            out[key] = _drop_personal(item, models)
    return out


def _blank(value: Any, key: str = "value") -> Any:
    """The same shape, with every text except a state or a kind replaced by its key."""
    if isinstance(value, dict):
        return {name: _blank(item, name) for name, item in value.items()}
    if isinstance(value, list):
        return [_blank(item, key) for item in value]
    return f"<{key}>" if isinstance(value, str) and key not in ("state", "kind") else value


def _model_of(choice: Any) -> Any:
    return (choice.get("value") or choice.get("modelId")) if isinstance(choice, dict) else None


def _used_models(value: Any) -> set[str]:
    """Every model this session had selected at some point."""
    found: set[str] = set()
    if isinstance(value, list):
        for item in value:
            found |= _used_models(item)
    elif isinstance(value, dict):
        for item in value.values():
            found |= _used_models(item)
        used = [value.get("currentModelId"),
                value.get("currentValue") if value.get("id") == "model" else None]
        found |= {model for model in used if isinstance(model, str)}
    return found


def _account_texts(value: Any) -> set[str]:
    """What the account fields say, to take the same words out of free text too."""
    if isinstance(value, list):
        return set().union(*(_account_texts(item) for item in value))
    if not isinstance(value, dict):
        return set()
    found = set().union(*(_account_texts(item) for item in value.values()))
    return found | {item for key, item in value.items()
                    if _ACCOUNT_KEY.fullmatch(key) and isinstance(item, str) and len(item) >= 4
                    and not item.startswith("<")}


def redact_frames(frames: list[dict], workspace: str) -> list[dict]:
    """The frames without machine, person and account. The same id always becomes the
    same short id, so the two sides still agree."""
    from capture_acp_capabilities import redact

    from garuda.acp.session_replay import WORKSPACE

    places = {**{text: "<account>" for text in _account_texts(frames)},
              workspace: WORKSPACE, os.path.realpath(workspace): WORKSPACE,
              str(Path.home()): HOME, os.path.realpath(Path.home()): HOME}
    ids: dict[str, str] = {}

    def short_id(match: re.Match) -> str:
        return ids.setdefault(match.group(), f"{match.group('prefix') or 'id'}-{len(ids) + 1}")

    return _walk(_drop_personal(frames, _used_models(frames)),
                 lambda text: redact(_ID.sub(short_id, text), places))


def _leaves(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}.{index}")
    elif isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.<key>", key
            yield from _leaves(item, f"{path}.{key}")


def _own_names() -> list[str]:
    """This user's account name and this computer's name."""
    host = socket.gethostname().split(".")[0]
    names = {os.environ.get("USER", ""), Path.home().name, host}
    return [name for name in names if len(name) >= 4 and name.lower() not in _SHARED_NAMES]


def leaks(records: list[dict]) -> list[str]:
    """Where a record still holds something private; never the value itself."""
    from capture_acp_capabilities import _EMAIL, _TOKENISH

    from garuda.context.redact import redact_text

    names = [re.compile(re.escape(name), re.I) for name in _own_names()]
    found = []
    for number, record in enumerate(records, start=1):
        for path, text in _leaves(record):
            kinds = [kind for kind, pattern in (("e-mail address", _EMAIL),
                                                ("token", _TOKENISH), ("path", _HOME_PATH))
                     if pattern.search(text)]
            kinds += ["user or computer name"] * any(name.search(text) for name in names)
            kinds += [finding.kind for finding in redact_text(text)[1]]
            found += [f"line {number}, {path.lstrip('.')}: {kind}" for kind in kinds]
    return found


# --- record and update ----------------------------------------------------------------

class Refused(Exception):
    """The recording was not written; the message says why."""


def _make_repo(path: Path) -> None:
    (path / "README.md").write_text("# Example\n", encoding="utf-8")
    (path / "notes.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(path)], check=True)


def _read_raw(raw: Path) -> list[dict]:
    frames = []
    for number, line in enumerate(raw.read_text(encoding="utf-8").splitlines(), start=1):
        entry = json.loads(line)
        try:
            message = json.loads(entry["line"])
        except ValueError:
            message = None
        if not isinstance(message, dict):
            raise Refused(f"message {number} (from {entry['from']}) is not a JSON-RPC message")
        frames.append({"from": entry["from"], "message": message})
    return frames


async def record(command: list[str], *, harness: str, scenario: str, options: dict[str, str],
                 permission: str, out: Path) -> Path:
    from garuda.acp import session_replay
    from garuda.acp.protocol import AcpError
    from garuda.runtime.roles import RoleRefused

    wanted = session_replay.SCENARIOS[scenario]
    # Both directories go at the end, so an unredacted message is never left behind.
    with tempfile.TemporaryDirectory(prefix="garuda-record-") as private, \
            tempfile.TemporaryDirectory(prefix="garuda-record-repo-") as repo:
        workspace = os.path.realpath(repo)
        _make_repo(Path(workspace))
        raw = Path(private) / "raw.jsonl"
        try:
            result = await session_replay.play(
                [sys.executable, str(Path(__file__).resolve()), "_tap", str(raw), *command],
                wanted, harness=harness, cwd=workspace, options=options, permission=permission,
                timeout=session_replay.LIVE_TIMEOUT)
        except (AcpError, RoleRefused) as exc:
            raise Refused(f"the turn did not start: {exc}") from exc
        if not wanted.shown(result):
            seen = [event["kind"] for event in result["events"]]
            stop = {key: result["stop"][key] for key in ("stop_reason", "approval_denied", "error")}
            raise Refused(f"the turn does not show {scenario}: {stop}, "
                          f"{len(result['approvals'])} approvals, events {seen}")
        frames = redact_frames(_read_raw(raw), workspace)
    hello = next((f["message"]["result"] for f in frames if f["from"] == "agent"
                  and isinstance(f["message"].get("result"), dict)), {})
    info = hello.get("agentInfo") or {}
    version = info.get("version") or "unknown"
    header = {"recording": 1, "harness": harness, "adapter": info.get("name") or "unknown",
              "adapter_version": version, "scenario": scenario,
              "recorded": _dt.date.today().isoformat(), "options": options,
              "permission": permission}
    if found := leaks([header, *frames]):
        raise Refused("it still holds something private:\n  " + "\n  ".join(found))
    if not re.fullmatch(r"[\w.+-]+", f"{harness}-{version}"):
        raise Refused("the harness name or the adapter version cannot name a directory")
    target = out / f"{harness}-{version}" / f"{scenario}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(line, ensure_ascii=False) + "\n"
                              for line in [header, *frames]), encoding="utf-8")
    return target


def _pairs(values: list[str]) -> dict[str, str]:
    pairs = dict(value.partition("=")[::2] for value in values)
    if not all(key and value for key, value in pairs.items()):
        raise SystemExit("--option takes ID=VALUE, for example --option model=haiku")
    return pairs


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["_tap"]:
        return tap(argv[1], argv[2:])

    from garuda.acp import session_replay

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the recordings directory")
    commands = parser.add_subparsers(dest="action", required=True)
    one = commands.add_parser("record", help="record one scenario (sends one real prompt)")
    one.add_argument("--harness", required=True, help="Garuda's runtime id, e.g. claude or codex")
    one.add_argument("--scenario", required=True, choices=sorted(session_replay.SCENARIOS))
    one.add_argument("--option", action="append", default=[], metavar="ID=VALUE",
                     help="a session option to set first, e.g. model=haiku")
    one.add_argument("--permission", default="smart",
                     help="the most the harness's own mode may allow (default: smart)")
    one.add_argument("command", nargs=argparse.REMAINDER, help="-- then the adapter command")
    again = commands.add_parser("update", help="rewrite the stored results (runs no harness)")
    again.add_argument("names", nargs="*", metavar="HARNESS-VERSION/SCENARIO")
    args = parser.parse_args(argv)

    if args.action == "record":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("give the adapter command after --")
        try:
            target = asyncio.run(record(command, harness=args.harness, scenario=args.scenario,
                                        options=_pairs(args.option), permission=args.permission,
                                        out=args.out))
        except Refused as refusal:
            print(f"not written: {refusal}", file=sys.stderr)
            return 1
        print(f"wrote {target}\nRead all of it before you commit it.")
        chosen = [target]
    else:
        chosen = [path for path in session_replay.recordings(args.out)
                  if not args.names or session_replay.recording_id(path) in args.names]
        if len(chosen) < len(set(args.names)) or not chosen:
            parser.error("no such recording")
    for path in chosen:
        changed = asyncio.run(session_replay.update_expected(path))
        print(f"{'updated' if changed else 'unchanged'} {session_replay.recording_id(path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
