"""Readable non-JSON output for `garuda run` on an ACP runtime (#654).

Without ``--json`` an ACP run printed every event as ``[kind tN] {payload repr}``:
one line per streamed chunk, and diff bodies (file content) on stdout. The human
formatter joins chunks, prints one line per tool call, and summarises a diff as
its path and line counts. ``--json`` keeps every event in full.
"""

import json
import sys

import pytest

from garuda.interfaces import main as cli
from garuda.interfaces.main import main
from garuda.runtime.events import RuntimeEvent
from garuda.runtime.events import RuntimeEventKind as Kind
from tests.test_runtime_cli import _git_workspace, _install_shim, _on_path, _trusted_settings

SECRET = "API_KEY=[REDACTED:api-token]"


def _event(kind, payload, *, turn=1, seq=0):
    return RuntimeEvent(kind=kind, session_id="s-1", turn=turn, seq=seq, payload=payload)


def _events():
    payloads = [
        (Kind.OUTBOUND_PROMPT, {"digest": "d" * 64, "chars": 12}),
        (Kind.MESSAGE, {"chunk": "alc"}),
        (Kind.MESSAGE, {"text": "", "acp_update": "available_commands_update"}),
        (Kind.MESSAGE, {"chunk": "hemy "}),
        (Kind.MESSAGE, {"text": "", "acp_update": "usage_update", "usage": {}}),
        (Kind.MESSAGE, {"chunk": "done"}),
        (Kind.TOOL_CALL, {"tool_call_id": "c1", "title": "Edit .env", "kind": "edit",
                          "status": "pending", "locations": [{"path": ".env"}]}),
        (Kind.TOOL_RESULT, {"tool_call_id": "c1", "status": "diff", "path": ".env",
                            "old_text": "A=1\n", "new_text": f"A=1\n{SECRET}\n"}),
        (Kind.TOOL_RESULT, {"tool_call_id": "c1", "status": "completed", "content": SECRET}),
        (Kind.LIFECYCLE, {"state": "approval_settled", "approval_id": "a1", "tool_kind": "edit",
                          "outcome": "deny", "reason": "headless"}),
        (Kind.LIFECYCLE, {"state": "completed", "stop_reason": "end_turn"}),
    ]
    return [_event(kind, payload, seq=i) for i, (kind, payload) in enumerate(payloads)]


def test_human_output_joins_chunks_and_never_prints_payloads_or_diff_bodies():
    lines = cli._acp_events_text(_events())
    out = "\n".join(lines)
    assert "{'" not in out and "[REDACTED" not in out and "API_KEY" not in out
    assert "alchemy done" in lines
    assert [line for line in lines if "Edit .env" in line and "edit" in line and "pending" in line] \
        == ["[tool] Edit .env (edit, pending)"]
    assert "[diff] .env (+1 -0)" in lines
    assert "[tool] Edit .env completed" in lines
    assert "[approval] denied (headless)" in lines
    assert "[lifecycle] completed end_turn" in lines
    for internal in ("outbound_prompt", "available_commands_update", "usage"):
        assert internal not in out


def test_chunks_of_different_turns_are_not_joined():
    events = [_event(Kind.MESSAGE, {"chunk": "first"}, turn=1),
              _event(Kind.MESSAGE, {"chunk": "second"}, turn=2, seq=1)]
    assert cli._acp_events_text(events) == ["first", "second"]


def test_message_text_carries_no_terminal_control_sequences():
    events = [_event(Kind.MESSAGE, {"chunk": "a\x1b]0;pwned\x07b\r\n"}),
              _event(Kind.MESSAGE, {"chunk": "c\td"}, seq=1)]
    assert cli._acp_events_text(events) == ["a ]0;pwned b\nc\td"]


def test_thoughts_usage_and_errors_are_single_bounded_lines():
    events = [
        _event(Kind.MESSAGE, {"thought": "think\nhard "}),
        _event(Kind.MESSAGE, {"thought": "now"}, seq=1),
        _event(Kind.MESSAGE, {"text": "", "acp_update": "usage_update",
                              "usage": {"context_used": 10, "context_size": 100,
                                        "rate_limit": {"status": "ok"}}}, seq=2),
        _event(Kind.ERROR, {"message": "boom\n" + "x" * 900, "code": "E1"}, seq=3),
    ]
    lines = cli._acp_events_text(events)
    assert lines[:2] == ["[thought] think hard now", "[usage] context 10/100"]
    assert lines[2].startswith("[error] E1: boom x") and len(lines[2]) < 520
    assert len(lines) == 3


def test_json_output_is_unchanged():
    events = _events()
    expected = [json.dumps({"session_id": e.session_id, "kind": e.kind.value, "turn": e.turn,
                            "seq": e.seq, "payload": e.payload}) for e in events]
    assert [cli._acp_event_json(e) for e in events] == expected


def _run_diff_profile(tmp_path, monkeypatch, capsys, *flags):
    """``garuda run`` on the fake agent's diff scenario; returns (code, stdout, stderr)."""
    ws = _git_workspace(tmp_path)
    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="diff")
    _trusted_settings(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "argv", ["garuda", "run", "-t", "edit it", "--workspace", str(ws),
                                      "--runtime", "fakeacp", *flags])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    return exited.value.code, captured.out, captured.err


def test_garuda_run_prints_a_diff_summary_not_its_body(tmp_path, monkeypatch, capsys):
    code, out, err = _run_diff_profile(tmp_path, monkeypatch, capsys)
    assert code == 0, out + err
    assert "[tool] edit a.py (edit, completed)" in out
    assert "[diff] a.py (+1 -0)" in out
    assert "x = 1" not in out and "{'" not in out


def test_garuda_run_json_still_carries_full_events(tmp_path, monkeypatch, capsys):
    code, out, err = _run_diff_profile(tmp_path, monkeypatch, capsys, "--json")
    assert code == 0, out + err
    # stdout is JSONL only (the summary goes to stderr).
    records = [json.loads(line) for line in out.splitlines() if line.strip()]
    (diff,) = [r for r in records if r["payload"].get("status") == "diff"]
    assert diff["payload"]["new_text"] == "x = 1"
