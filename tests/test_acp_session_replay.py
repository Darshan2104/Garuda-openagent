"""Real ACP sessions, replayed through the real adapter code (#1277).

The recordings under ``tests/fixtures/acp_sessions/`` came from real, logged-in
harnesses (``scripts/record_acp_session.py``). Nothing here needs a harness, a login
or a network: :mod:`garuda.acp.replay_agent` plays the harness's side.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from garuda.acp import adapter, replay_agent, session_replay
from garuda.acp.normalize import AcpNormalizer
from tests.planted_bugs import Fault, assert_catches

ROOT = Path(__file__).resolve().parents[1]
SESSIONS = ROOT / "tests" / "fixtures" / "acp_sessions"
RECORDINGS = session_replay.recordings(SESSIONS)
CLAUDE = SESSIONS / "claude-0.110.1"
CODEX = SESSIONS / "codex-2.9.0"
FAKE_SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"


def _script():
    spec = importlib.util.spec_from_file_location(
        "record_acp_session", ROOT / "scripts" / "record_acp_session.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _changed(tmp_path, source: Path, change) -> Path:
    """A copy of a recording (and its stored result) with its lines changed."""
    header, frames = replay_agent.read_recording(str(source))
    frames = change(frames) or frames
    target = tmp_path / source.parent.name / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("".join(json.dumps(line) + "\n" for line in [header, *frames]))
    session_replay.expected_path(target).write_bytes(
        session_replay.expected_path(source).read_bytes())
    return target


def _sent(frames, method):
    return next(f["message"] for f in frames if f["message"].get("method") == method)


# --- the recordings -----------------------------------------------------------------

@pytest.mark.parametrize("recording", RECORDINGS, ids=session_replay.recording_id)
async def test_a_recorded_session_still_gives_its_stored_result(recording):
    problems = await session_replay.check(recording)
    assert not problems, "\n".join(problems)


def test_the_recorded_scenarios_and_versions():
    six = {"plain-reply", "edit-allowed", "command-rejected", "tool-fails", "cancelled",
           "artifact-reply"}
    assert {path.stem for path in CLAUDE.glob("*.jsonl")} == six
    # Codex's rejected command is not recorded: see docs/development/session-recordings.md.
    assert {path.stem for path in CODEX.glob("*.jsonl")} == {
        "edit-allowed", "command-allowed", "cancelled"}
    for path in RECORDINGS:
        header, frames = replay_agent.read_recording(str(path))
        info = frames[1]["message"]["result"]["agentInfo"]
        assert path.parent.name == f"{header['harness']}-{info['version']}"
        assert (header["scenario"], header["adapter_version"]) == (path.stem, info["version"])


def test_the_committed_recordings_hold_nothing_private(monkeypatch):
    script = _script()
    monkeypatch.setattr(script, "_own_names", lambda: [])  # whoever runs this did not record them
    for path in RECORDINGS:
        header, frames = replay_agent.read_recording(str(path))
        assert script.leaks([header, *frames]) == [], path
        stored = json.loads(session_replay.expected_path(path).read_text(encoding="utf-8"))
        for event in stored["events"]:
            event["payload"].pop("digest", None)  # of the prompt: long, but no token
        assert script.leaks([stored]) == [], path


# --- a broken Garuda is caught --------------------------------------------------------

async def _claude_edit(_root):
    problems = await session_replay.check(CLAUDE / "edit-allowed.jsonl")
    assert not problems, "\n".join(problems)


async def _claude_rejected(_root):
    problems = await session_replay.check(CLAUDE / "command-rejected.jsonl")
    assert not problems, "\n".join(problems)


def _drop_tool_results(mp):
    mp.setattr(AcpNormalizer, "_on_tool_call_update", lambda self, update, known_id="": [])


def _drop_usage(mp):
    mp.setattr(AcpNormalizer, "_on_usage", AcpNormalizer._on_unknown)


def _forget_denials(mp):
    real = adapter.AcpRuntime.permission_response

    async def forgetful(self, *, approval_id, allow):
        await real(self, approval_id=approval_id, allow=allow)
        self._denied.clear()

    mp.setattr(adapter.AcpRuntime, "permission_response", forgetful)


def _allow_for_good(mp):
    mp.setattr(adapter, "_pick_option", lambda options, allow: next(
        o["optionId"] for o in options if o["kind"] == "allow_always"))


@pytest.mark.parametrize("scenario, fault", [
    (_claude_edit, Fault("tool-results-dropped", _drop_tool_results,
                         r"result\.events: had \d+ items, now \d+")),
    (_claude_edit, Fault("usage-dropped", _drop_usage, r"result\.usage: was .*, now null")),
    (_claude_rejected, Fault("denial-forgotten", _forget_denials,
                             r"result\.stop\.approval_denied: was true, now false")),
    (_claude_edit, Fault("allows-for-good", _allow_for_good,
                         r'different at frame \d+ .*optionId: was "allow-once", '
                         r'now "allow-with-updates"')),
], ids=lambda value: getattr(value, "name", ""))
def test_a_planted_adapter_bug_fails_the_replay(scenario, fault, tmp_path):
    assert_catches(scenario, fault, tmp_path)


# --- the replayer -------------------------------------------------------------------

async def test_a_different_message_from_garuda_is_named(tmp_path):
    def other_version(frames):
        _sent(frames, "initialize")["params"]["clientInfo"]["version"] = "0.0.9"

    copy = _changed(tmp_path, CLAUDE / "plain-reply.jsonl", other_version)
    (problem,) = await session_replay.check(copy, allowed=[])
    assert problem == ("Garuda sent something different at frame 1 (initialize): "
                       'initialize.params.clientInfo.version: was "0.0.9", now "0.1.0"')


async def test_a_message_garuda_no_longer_sends_is_a_problem(tmp_path):
    def one_more(frames):
        frames.append({"from": "garuda", "message": {
            "jsonrpc": "2.0", "id": 6, "method": "session/close", "params": {}}})

    copy = _changed(tmp_path, CLAUDE / "plain-reply.jsonl", one_more)
    (problem,) = await session_replay.check(copy, allowed=[])
    assert problem.startswith("Garuda never sent everything it sent when this was recorded")


async def test_a_message_the_recording_does_not_have_is_a_problem(tmp_path):
    def without_mode(frames):
        # The replay still asks for the header's options, so the mode is one too many.
        drop = [i for i, f in enumerate(frames)
                if f["message"].get("params", {}).get("configId") == "mode"
                or f["message"].get("id") == 4]
        return [f for i, f in enumerate(frames) if i not in drop]

    copy = _changed(tmp_path, CLAUDE / "plain-reply.jsonl", without_mode)
    (problem,) = await session_replay.check(copy, allowed=[])
    assert "session/set_config_option.method: " in problem


async def test_an_allowed_difference_needs_a_match_and_a_reason(tmp_path):
    def other(frames):
        _sent(frames, "initialize")["params"]["clientInfo"]["version"] = "0.0.9"
        frames[-1]["message"]["result"]["stopReason"] = "max_tokens"

    copy = _changed(tmp_path, CLAUDE / "plain-reply.jsonl", other)
    reason = {"recording": "claude-*/plain-reply", "reason": "test"}
    allowed = [{**reason, "where": "sent.initialize.params.clientInfo.version"},
               {**reason, "where": "result.stop.stop_reason"},
               {**reason, "where": "result.events.*.payload.*stop_reason"}]
    assert await session_replay.check(copy, allowed=allowed) == []
    (stale,) = await session_replay.check(
        copy, allowed=[*allowed, {**reason, "where": "result.usage.*"}])
    assert "'result.usage.*' matched nothing in claude-0.110.1/plain-reply" in stale

    listed = tmp_path / session_replay.ALLOWED_FILE
    for bad in ({**reason, "where": "result.usage", "reason": " "},
                {"recording": "*", "where": "result.usage"}, {**reason, "where": "usage"}):
        listed.write_text(json.dumps([bad]))
        with pytest.raises(ValueError, match=session_replay.ALLOWED_FILE):
            session_replay.allowed_differences(tmp_path)


def test_the_committed_allowed_differences_are_valid():
    session_replay.allowed_differences(SESSIONS)


# --- the recorder -------------------------------------------------------------------

def _record(script, out: Path, adapter_side: Path) -> int:
    """Record a session whose "real adapter" is a replay of ``adapter_side``."""
    header, _frames = replay_agent.read_recording(str(adapter_side))
    options = [word for pair in header["options"].items()
               for word in ("--option", "=".join(pair))]
    return script.main([
        "--out", str(out), "record", "--harness", header["harness"],
        "--scenario", header["scenario"], *options, "--",
        sys.executable, "-I", replay_agent.__file__, str(adapter_side),
        # The real session directory is a new one, not the redacted name.
        str(out.parent / "adapter-report"), "--allow", "session/new.params.cwd"])


@pytest.mark.parametrize("source", [CLAUDE / "tool-fails.jsonl", CODEX / "edit-allowed.jsonl"],
                         ids=session_replay.recording_id)
def test_recording_a_replay_gives_the_same_recording(source, tmp_path):
    assert _record(_script(), tmp_path / "out", source) == 0
    again = tmp_path / "out" / source.parent.name / source.name
    now, then = (replay_agent.read_recording(str(path))[1] for path in (again, source))
    # Each side's own order: Garuda's next request may cross an update nobody waits for.
    for side in ("garuda", "agent"):
        assert [f for f in now if f["from"] == side] == [f for f in then if f["from"] == side]
    assert len(now) == len(then)
    assert session_replay.expected_path(again).read_text() == \
        session_replay.expected_path(source).read_text()


def _say(text):
    def change(frames):
        chunk = next(f for f in frames if f["message"].get("params", {}).get("update", {}).get(
            "sessionUpdate") == "agent_message_chunk")
        chunk["message"]["params"]["update"]["content"]["text"] = f"hello {text}"
    return change


def _secret_is_refused(root):
    script = _script()
    side = _changed(root / "side", CLAUDE / "plain-reply.jsonl", _say(FAKE_SECRET))
    code = _record(script, root / "out", side)
    written = [path.name for path in (root / "out").rglob("*") if path.is_file()]
    assert (code, written) == (1, []), f"a recording with a secret was written: {written}"


def test_the_recorder_refuses_a_recording_with_a_secret(tmp_path, capsys):
    _secret_is_refused(tmp_path)
    said = capsys.readouterr().err
    assert "not written" in said and "aws-key" in said
    assert FAKE_SECRET not in said


def test_the_secret_check_is_what_refuses(tmp_path):
    def blind(mp):
        mp.setattr("garuda.context.redact.redact_text", lambda text: (text, []))

    assert_catches(_secret_is_refused, Fault("blind-secret-check", blind,
                                             r"a recording with a secret was written"), tmp_path)


@pytest.mark.parametrize("text, kind", [
    ("Bearer abcdefgh.12345678", "bearer"), ("password=hunter2hunter2", "credential"),
    ("/Users/somebody/code", "path"), ("made by Tester99", "user or computer name")])
def test_what_else_counts_as_private(text, kind, monkeypatch):
    script = _script()
    monkeypatch.setattr(script, "_own_names", lambda: ["tester99"])
    (found,) = script.leaks([{"message": {"params": [text]}}])
    assert found == f"line 1, message.params.0: {kind}"


def test_a_turn_that_does_not_show_its_scenario_is_not_written(tmp_path, capsys):
    side = _changed(tmp_path / "side", CLAUDE / "plain-reply.jsonl", _say(""))
    header = side.read_text().replace('"plain-reply"', '"artifact-reply"', 1)
    side.write_text(header.replace(session_replay.SCENARIOS["plain-reply"].prompt, json.dumps(
        session_replay.SCENARIOS["artifact-reply"].prompt)[1:-1]))
    assert _record(_script(), tmp_path / "out", side) == 1
    assert "does not show artifact-reply" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_redaction_of_account_commands_models_and_ids():
    session, call = "0e6b1c9e-1111-4222-8333-944445555666", "toolu_01AbCdEfGhIjKlMnOp"
    options = [{"id": "model", "currentValue": "small",
                "options": [{"value": "small"}, {"value": "not-public-yet"}]}]
    frames = _script().redact_frames([
        {"method": "_auth/status_update", "params": {"state": "authenticated", "accounts": [
            {"label": "Acme plan", "organization": "Acme Widgets", "email": "a@example.com"}]}},
        {"sessionId": session, "configOptions": options},
        {"availableCommands": [{"name": "my-private-skill"}], "sessionId": session},
        {"_claude/rateLimit": {"status": "allowed", "utilization": 0.7, "resetsAt": 1}},
        {"toolCallId": call, "title": "/tmp/repo/a.txt for Acme Widgets", call: 1},
    ], "/tmp/repo")
    assert frames[0]["params"] == {"state": "authenticated", "accounts": [
        {"label": "<label>", "organization": "<organization>", "email": "<email>"}]}
    assert frames[1] == {"sessionId": "id-1", "configOptions": [
        {"id": "model", "currentValue": "small", "options": [{"value": "small"}]}]}
    assert frames[2]["sessionId"] == "id-1"
    assert [c["name"] for c in frames[2]["availableCommands"]] == ["example"]
    assert frames[3]["_claude/rateLimit"] == {"status": "allowed", "resetsAt": 1795705200}
    assert frames[4] == {"toolCallId": "toolu-2", "title": "/workspace/a.txt for <account>",
                         "toolu-2": 1}


def test_update_rewrites_only_what_changed(tmp_path, capsys, monkeypatch):
    script = _script()
    copy = _changed(tmp_path, CLAUDE / "plain-reply.jsonl", lambda frames: None)
    stored = session_replay.expected_path(copy)
    before = stored.read_text()
    assert script.main(["--out", str(tmp_path), "update"]) == 0
    assert "unchanged claude-0.110.1/plain-reply" in capsys.readouterr().out
    _drop_usage(monkeypatch)
    assert script.main(["--out", str(tmp_path), "update", "claude-0.110.1/plain-reply"]) == 0
    assert "updated claude-0.110.1/plain-reply" in capsys.readouterr().out
    assert stored.read_text() != before
    with pytest.raises(SystemExit):
        script.main(["--out", str(tmp_path), "update", "claude-0.110.1/no-such"])
