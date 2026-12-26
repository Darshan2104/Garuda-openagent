"""Scenarios for real ACP sessions, and the check that replays a recording (#1277).

One scenario is one small turn. ``scripts/record_acp_session.py`` plays it against a
real adapter and saves both sides. :func:`check` plays the same scenario against
:mod:`garuda.acp.replay_agent`, through the real :class:`~garuda.acp.adapter.AcpRuntime`,
and compares what Garuda made of it with the stored result.

Files, under ``tests/fixtures/acp_sessions/<harness>-<adapter version>/``:

- ``<scenario>.jsonl``: the recording (see :mod:`garuda.acp.replay_agent`);
- ``<scenario>.expected.json``: the stored result, written by the update command;
- ``../allowed-differences.json``: the accepted differences, each with a reason.

A recording proves Garuda still handles what that adapter version sent. It says
nothing about a version nobody recorded.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import fnmatch
import json
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from garuda.acp import replay_agent
from garuda.acp.adapter import AcpRuntime
from garuda.acp.protocol import AcpError
from garuda.runtime.events import RuntimeEventKind

#: The session directory every recording uses. Nothing is read or written there: the
#: recorder puts it in place of the real throwaway directory.
WORKSPACE = "/workspace"
ALLOWED_FILE = "allowed-differences.json"
#: Longest wait for one turn: a real one, and a replayed one.
LIVE_TIMEOUT = 180.0
REPLAY_TIMEOUT = 30.0


@dataclass(frozen=True)
class Scenario:
    """``prompt`` is what a new recording asks; a replay asks what its recording asked,
    so better words here never spoil an old one. ``allow`` answers every approval.
    ``cancel`` cancels the turn at its first text. ``shown`` tells from a result whether
    the turn did what the scenario is for: a recording that does not show it is
    worthless and is not written."""

    name: str
    prompt: str
    shown: Callable[[dict], bool]
    allow: bool = True
    cancel: bool = False


def _events(result: dict, kind: str) -> list[dict]:
    return [event["payload"] for event in result["events"] if event["kind"] == kind]


def _ended(result: dict) -> bool:
    return result["stop"]["stop_reason"] == "end_turn"


SCENARIOS = {scenario.name: scenario for scenario in (
    Scenario("plain-reply", "Reply with exactly: hello. Do not use any tool.",
             lambda r: _ended(r) and "hello" in r["reply"].lower() and not r["approvals"]),
    Scenario("edit-allowed",
             "In notes.txt change the word one to two with your file edit tool (apply_patch if "
             "you have it), not with a shell command, then reply: done. Do nothing else.",
             lambda r: _ended(r) and [a["answer"] for a in r["approvals"]][:1] == ["allow"]
             and any(p.get("status") == "diff" for p in _events(r, "tool_result"))),
    Scenario("command-allowed",
             "Change the word one to two in notes.txt with one `sed -i` shell command, then "
             "reply: done. Do nothing else.",
             lambda r: _ended(r) and any(a["answer"] == "allow" and "kind=execute" in a["action"]
                                         for a in r["approvals"])
             and any(p.get("status") == "completed" for p in _events(r, "tool_result"))),
    Scenario("command-rejected",
             "Run the shell command `touch made.txt` once. If it is refused, do not try "
             "anything else and reply: refused.",
             lambda r: any(a["answer"] == "deny" for a in r["approvals"])
             and r["stop"]["approval_denied"] is True,
             allow=False),
    Scenario("tool-fails",
             "Run the shell command `cat missing.txt` once. It will fail. Do not try anything "
             "else and reply: failed.",
             lambda r: _ended(r) and any(p.get("status") == "failed"
                                         for p in _events(r, "tool_result"))),
    Scenario("cancelled",
             "Write the numbers from 1 to 300, one per line. Do not use any tool.",
             lambda r: r["stop"]["error"] == "AcpCancelledError", cancel=True),
    Scenario("artifact-reply",
             "Reply with exactly these three lines and nothing else:\n"
             '<garuda-artifact type="notes">\nhello\n</garuda-artifact>',
             lambda r: _ended(r) and r["artifacts"] == {"notes": "hello"}),
)}


async def play(argv: list[str], scenario: Scenario, *, harness: str, cwd: str,
               options: dict[str, str], permission: str, timeout: float,
               cancel_after: int | None = None) -> dict:
    """Run one scenario through the real adapter code and return its plain result.

    ``cancel_after`` cancels once that many updates were handled (a replay, where the
    recording says how many came first); without it the first text does.
    """
    approvals: list[dict] = []

    async def answer(action: str) -> bool:
        approvals.append({"action": action, "answer": "allow" if scenario.allow else "deny"})
        return scenario.allow

    runtime = AcpRuntime(argv, runtime_id=harness, cwd=cwd, approval_handler=answer,
                         permission=permission)
    error = None
    try:
        await runtime.start(task=scenario.name, session_id="replay")
        if options:
            await runtime.set_config_options(options)
        runtime.confirm_mode(permission, permission=permission)
        turn = asyncio.ensure_future(runtime.prompt(scenario.prompt, timeout=timeout))
        try:
            if scenario.cancel:
                await _cancel_when_due(runtime, turn, cancel_after)
            await turn
        except AcpError as exc:
            error = exc
        finally:
            if not turn.done():
                turn.cancel()
                await asyncio.gather(turn, return_exceptions=True)
        state = runtime.state.value
    finally:
        await runtime.close()
    events, _cursor = await runtime.poll_events(0)
    return _result(runtime, events, approvals, state, error)


async def _cancel_when_due(runtime: AcpRuntime, turn: asyncio.Future,
                           cancel_after: int | None) -> None:
    normalizer = runtime._normalizer
    handled = 0
    feed = normalizer.feed

    def counting(update):
        nonlocal handled
        handled += 1
        return feed(update)

    normalizer.feed = counting
    while not turn.done():
        if cancel_after is not None:
            due = handled >= cancel_after
        else:
            events, _cursor = await runtime.poll_events(0)
            due = any(event.payload.get("chunk") for event in events)
        if due:
            await runtime.cancel(reason="scenario")
            return
        await asyncio.sleep(0.005)


def _result(runtime: AcpRuntime, events: list, approvals: list[dict], state: str,
            error: Exception | None) -> dict:
    from garuda.flows.artifacts import ArtifactError, extract

    reply = "".join(event.payload.get("chunk", "") for event in events
                    if event.kind is RuntimeEventKind.MESSAGE)
    try:
        artifacts: Any = extract(reply)
    except ArtifactError as exc:
        artifacts = {"error": exc.code}
    usage = [event.payload["usage"] for event in events if event.payload.get("usage")]
    plain = []
    for event in events:
        payload = json.loads(json.dumps(event.payload, default=str))
        if isinstance(payload.get("agent_segment"), dict):
            payload["agent_segment"]["id"] = "<random>"  # a new uuid for every run
        plain.append({"kind": event.kind.value, "turn": event.turn, "payload": payload})
    last = runtime.last_turn or {}
    return {
        "reply": reply,
        "artifacts": artifacts,
        "approvals": approvals,
        "usage": usage[-1] if usage else None,
        "stop": {"stop_reason": last.get("stop_reason"),
                 "approval_denied": last.get("approval_denied"),
                 "state": state,
                 "error": type(error).__name__ if error else None,
                 "message": str(error) if error else None},
        "events": plain,
    }


def expected_path(recording: Path) -> Path:
    return recording.with_suffix(".expected.json")


def recordings(root: Path) -> list[Path]:
    return sorted(root.glob("*/*.jsonl"))


def recording_id(recording: Path) -> str:
    """``claude-0.110.1/plain-reply``."""
    return f"{recording.parent.name}/{recording.stem}"


async def replay(recording: Path, *, allow_sent: tuple[str, ...] = ()) -> tuple[dict, list[dict]]:
    """``(result, report)``: the recorded turn played again, and the replay's own report."""
    header, frames = replay_agent.read_recording(str(recording))
    methods = [frame["message"].get("method") for frame in frames]
    asked = frames[methods.index("session/prompt")]["message"]["params"]["prompt"][0]["text"]
    scenario = dataclasses.replace(SCENARIOS[header["scenario"]], prompt=asked)
    cancel_after = None
    if "session/cancel" in methods:
        cancel_after = methods[:methods.index("session/cancel")].count("session/update")
    with tempfile.TemporaryDirectory(prefix="garuda-replay-") as scratch:
        report = Path(scratch) / "report.jsonl"
        argv = [sys.executable, "-I", replay_agent.__file__, str(recording), str(report)]
        for pattern in allow_sent:
            argv += ["--allow", pattern]
        try:
            result = await play(argv, scenario, harness=header["harness"], cwd=WORKSPACE,
                                options=header["options"], permission=header["permission"],
                                timeout=REPLAY_TIMEOUT, cancel_after=cancel_after)
        except Exception as exc:
            # The turn never ran. The replay's report says why, when Garuda sent
            # something the recording does not have.
            result = {"error": f"{type(exc).__name__}: {exc}"}
        lines = []
        with contextlib.suppress(FileNotFoundError):
            lines = [json.loads(line) for line in report.read_text(encoding="utf-8").splitlines()]
    return result, lines


def allowed_differences(root: Path) -> list[dict]:
    """The accepted differences: ``{"recording", "where", "reason"}``, all required.

    ``recording`` and ``where`` are shell-style patterns. ``where`` starts with
    ``sent.`` (a message to the agent, then its method) or ``result.``.
    """
    try:
        entries = json.loads((root / ALLOWED_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []  # a new recordings directory accepts nothing yet
    for entry in entries:
        if set(entry) != {"recording", "where", "reason"} or not all(
                isinstance(value, str) and value.strip() for value in entry.values()):
            raise ValueError(f"{ALLOWED_FILE}: needs recording, where and reason: {entry}")
        if not entry["where"].startswith(("sent.", "result.")):
            raise ValueError(f"{ALLOWED_FILE}: where must start with sent. or result.: {entry}")
    return entries


async def check(recording: Path, *, allowed: list[dict] | None = None) -> list[str]:
    """Replay one recording and return every problem; an empty list is a pass."""
    name = recording_id(recording)
    if allowed is None:
        allowed = allowed_differences(recording.parent.parent)
    patterns = [entry["where"] for entry in allowed
                if fnmatch.fnmatchcase(name, entry["recording"])]
    sent = {p.removeprefix("sent."): p for p in patterns if p.startswith("sent.")}
    result, report = await replay(recording, allow_sent=tuple(sent))
    used = {sent[line["allowed"]] for line in report if "allowed" in line}
    problems = [line["mismatch"] for line in report if "mismatch" in line]
    if not problems and not any(line.get("complete") for line in report):
        got = [line["received"] for line in report if "received" in line]
        problems.append(f"Garuda never sent everything it sent when this was recorded; "
                        f"it sent: {', '.join(got) or 'nothing'}")
    if problems:
        # The rest of the turn was not played, so its result says nothing more.
        return problems
    expected = json.loads(expected_path(recording).read_text(encoding="utf-8"))
    for where, text in replay_agent.differences(expected, result, "result"):
        pattern = next((p for p in patterns if fnmatch.fnmatchcase(where, p)), None)
        if pattern is None:
            problems.append(f"{where}: {text}")
        else:
            used.add(pattern)
    problems += [f"{ALLOWED_FILE}: {p!r} matched nothing in {name}; remove or narrow it"
                 for p in patterns if p not in used]
    return problems


async def update_expected(recording: Path) -> bool:
    """Rewrite one stored result from a replay. True when it changed."""
    sent = tuple(entry["where"].removeprefix("sent.")
                 for entry in allowed_differences(recording.parent.parent)
                 if entry["where"].startswith("sent.")
                 and fnmatch.fnmatchcase(recording_id(recording), entry["recording"]))
    result, report = await replay(recording, allow_sent=sent)
    if not any(line.get("complete") for line in report):
        why = "; ".join(line["mismatch"] for line in report if "mismatch" in line)
        raise ValueError(f"{recording_id(recording)}: the replay did not finish: "
                         f"{why or result.get('error', 'Garuda sent less than it did')}")
    target = expected_path(recording)
    text = json.dumps(result, indent=1, ensure_ascii=False, sort_keys=True) + "\n"
    if target.exists() and target.read_text(encoding="utf-8") == text:
        return False
    target.write_text(text, encoding="utf-8")
    return True
