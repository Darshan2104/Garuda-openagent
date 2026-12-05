"""First-run CLI usability: fast help, --version, readable show/result, group exits."""

import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from garuda import __version__
from garuda.core.sessions import SessionStore
from garuda.interfaces.main import build_parser, main
from garuda.types import AgentResult


def _main(monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["garuda", *argv])
    with pytest.raises(SystemExit) as exited:
        main()
    captured = capsys.readouterr()
    return exited.value.code, captured.out, captured.err


def test_cli_entry_point_does_not_import_litellm():
    """litellm costs seconds to import; only the native model path needs it."""
    probe = (
        "import sys, garuda.interfaces.main\n"
        "heavy = sorted(m for m in ('litellm', 'openai', 'garuda.model.litellm_model') if m in sys.modules)\n"
        "print(heavy)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, timeout=120, check=True
    )
    assert done.stdout.strip() == "[]", done.stdout + done.stderr


def test_native_model_still_resolves_lazily():
    from garuda.model import LitellmModel
    from garuda.model.litellm_model import _parse_tool_calls
    from garuda.model.tool_calls import TOOL_ARG_PARSE_ERROR_KEY

    assert LitellmModel.__name__ == "LitellmModel"
    (call,) = _parse_tool_calls([{"id": "c1", "function": {"name": "f", "arguments": "{bad"}}])
    assert TOOL_ARG_PARSE_ERROR_KEY in call.arguments


def test_version_flag_prints_package_version(monkeypatch, capsys):
    code, out, _ = _main(monkeypatch, capsys, "--version")
    assert code == 0
    assert out.startswith(f"garuda {__version__}")
    if (Path(__file__).resolve().parents[1] / ".git").exists():
        assert "(git " in out  # a checkout names its commit


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["eval"],
        ["eval", "dual-model"],
        ["recipe"],
        ["lsp"],
        ["mcp"],
        ["config"],
        ["agent"],
        ["memory"],
        ["flow"],
        ["recovery"],
        ["approvals"],
        ["runtime"],
        ["starter"],
    ],
)
def test_missing_subcommand_prints_group_help_and_exits_2(monkeypatch, capsys, argv):
    code, out, err = _main(monkeypatch, capsys, *argv)
    assert code == 2
    assert out == ""
    assert err.startswith("usage: " + " ".join(["garuda", *argv]))
    assert "positional arguments:" in err  # the group's full help, not just usage


def test_bare_sessions_still_lists():
    from garuda.interfaces.main import missing_subcommand

    assert missing_subcommand(build_parser(), build_parser().parse_args(["sessions"])) is None


def test_render_fields_nests_instead_of_printing_reprs():
    from garuda.interfaces.text_fields import render_fields

    text = render_fields(
        {
            "status": "completed",
            "state": {"process": "exited", "work": "done"},
            "approvals": [],
            "candidates": ["claude", "codex"],
            "references": [{"schema": "s", "owner": {"kind": "summary"}}],
            "final_message": "done.\n",
        }
    )
    assert "{'" not in text and "[{" not in text
    assert text.splitlines() == [
        "status: completed",
        "state:",
        "  process: exited",
        "  work: done",
        "approvals: []",
        "candidates: claude, codex",
        "references:",
        "  - schema: s",
        "    owner:",
        "      kind: summary",
        "final_message: done.",
    ]


@pytest.fixture
def finished_session(tmp_path):
    store = SessionStore()
    sid = str(uuid.uuid4())
    store.begin(sid, task="say hi", model="m/x", agent="build", workspace=str(tmp_path))
    store.finish(sid, AgentResult(success=True, final_message="ok", messages=[], turns=1, metadata={}))
    return sid, tmp_path


def test_sessions_show_renders_nested_values_readably(monkeypatch, capsys, finished_session):
    sid, ws = finished_session
    code, out, _ = _main(monkeypatch, capsys, "sessions", "show", sid[:8], "--workspace", str(ws))
    assert code == 0
    assert "{'" not in out and "[{'" not in out
    assert "\nstate:\n  process: " in out


@pytest.mark.parametrize("ref", ["prefix", "latest", "full"])
def test_starter_result_accepts_the_refs_sessions_show_accepts(monkeypatch, capsys, finished_session, ref):
    sid, ws = finished_session
    selected = {"prefix": sid[:8], "latest": "latest", "full": sid}[ref]
    code, out, err = _main(monkeypatch, capsys, "starter", "result", selected, "--workspace", str(ws))
    assert code == 0, err
    assert out.startswith(f"session {sid}: ")
    assert '"coverage"' not in out and "{\n" not in out  # no raw JSON blocks
    assert "\ncoverage:\n  scope: selected-session" in out
    code, out, _ = _main(monkeypatch, capsys, "starter", "result", selected, "--workspace", str(ws), "--json")
    assert code == 0 and json.loads(out)["session_id"] == sid


def test_starter_result_unknown_ref_is_refused(monkeypatch, capsys, finished_session):
    _, ws = finished_session
    code, out, err = _main(monkeypatch, capsys, "starter", "result", "ffffffff", "--workspace", str(ws))
    assert code == 2 and "No session found" in err


def test_readable_fields_never_send_raw_escapes():
    from garuda.interfaces.text_fields import render_fields

    text = render_fields({"task": "fix\x1b]0;owned\x07 it", "nested": {"k\x1b[2J": ["a\x1bb"]},
                          "multi": "line one\nline two"})
    assert "\x1b" not in text and "\x07" not in text
    assert "\\x1b]0;owned\\x07" in text and "\\x1b[2J" in text and "a\\x1bb" in text
    assert "line one\nline two" in text
