"""`garuda runtime recover|reclaim|handoff` on a damaged session record (#1037).

A torn, missing or non-record ``meta.json`` is one typed ``Error:`` line on
stderr with exit 2, never a traceback; a recovery refusal never lands on
``--json`` stdout.
"""

from __future__ import annotations

import json
import sys

import pytest

from garuda.core.sessions import SessionStore
from garuda.interfaces.main import main

TORN = "bbbb1111-0000-4000-8000-000000000002"
MISSING = "cccc1111-0000-4000-8000-000000000003"
EMPTY_OBJECT = "dddd1111-0000-4000-8000-000000000004"
LIST = "eeee1111-0000-4000-8000-000000000005"
NO_CHECKPOINT = "aaaa1111-0000-4000-8000-000000000001"


def _meta(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-01T00:00:00+00:00",
        "task": "x",
    }


def _run(monkeypatch, capsys, *argv) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "argv", ["garuda", *argv])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    return exited.value.code, captured.out, captured.err


@pytest.fixture
def damaged_store():
    root = SessionStore().root
    for session_id, body in (
        (TORN, json.dumps(_meta(TORN), indent=2).encode()[:40]),
        (MISSING, None),
        (EMPTY_OBJECT, b"{}"),
        (LIST, b"[]"),
    ):
        directory = root / session_id
        directory.mkdir(parents=True)
        if body is not None:
            (directory / "meta.json").write_bytes(body)
    return root


COMMANDS = [
    ("runtime", "recover", "--session"),
    ("runtime", "recover", "--json", "--session"),
    ("runtime", "reclaim", "--session"),
    ("runtime", "handoff", "--to", "claude", "--session"),
]


@pytest.mark.parametrize("session_id", [TORN, MISSING, EMPTY_OBJECT, LIST])
@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: "-".join(c[1:-1]))
def test_damaged_meta_is_one_typed_line_on_stderr(
    damaged_store, monkeypatch, capsys, session_id, command
):
    code, out, err = _run(monkeypatch, capsys, *command, session_id)
    assert code == 2, err
    assert out == ""
    assert "Traceback" not in err
    assert len(err.strip().splitlines()) == 1, err
    assert err.startswith(
        f"Error: session.unreadable: session {session_id} metadata is unreadable ("
    ), err


def test_damaged_meta_reasons_name_the_fault(damaged_store, monkeypatch, capsys):
    expected = {
        TORN: "meta.json is not valid JSON",
        MISSING: "meta.json is missing",
        LIST: "meta.json is not a session record",
    }
    for session_id, reason in expected.items():
        _, _, err = _run(monkeypatch, capsys, "runtime", "recover", "--session", session_id)
        assert f"({reason})" in err, err


def test_recover_json_refusal_keeps_stdout_empty(monkeypatch, capsys):
    directory = SessionStore().root / NO_CHECKPOINT
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(json.dumps(_meta(NO_CHECKPOINT)))
    code, out, err = _run(
        monkeypatch, capsys, "runtime", "recover", "--session", NO_CHECKPOINT, "--json"
    )
    assert code == 1
    assert out == ""
    assert "recovery refused" in err and "Traceback" not in err
