"""Login hints name commands that exist in the harness CLI they point at."""

import re
from pathlib import Path

import pytest

from garuda.acp.catalog import builtin_manifest_dicts

ROOT = Path(__file__).resolve().parents[1]


def test_claude_login_hint_names_claude_auth_login():
    """Current Claude Code has no `claude login`; `claude auth login` signs in."""
    (claude,) = [m for m in builtin_manifest_dicts() if m["runtime_id"] == "claude"]
    assert "`claude auth login`" in claude["login"]["instructions"]


def test_no_shipped_text_tells_users_to_run_claude_login():
    stale = re.compile(r"\bclaude login\b")
    offenders = [
        str(path.relative_to(ROOT))
        for base in ("garuda", "docs")
        for path in (ROOT / base).rglob("*")
        if path.suffix in {".py", ".json", ".js", ".html", ".md", ".yaml"}
        and path.is_file()
        and stale.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert offenders == []


def test_dashboard_permission_refusal_names_a_flag_that_works():
    """The refusal pointed at the hidden, inert `--allow-run`; `--max-permission` is the fix."""
    from garuda.interfaces.main import build_parser
    from garuda.interfaces.web.live import LiveRuns, SpecError

    live = LiveRuns.__new__(LiveRuns)
    live.max_permission = "smart"
    with pytest.raises(SpecError) as refused:
        live.clamp_permission("yolo")
    message = str(refused.value)
    assert "--allow-run" not in message
    command = re.search(r"`(garuda web [^`]*)`", message).group(1)
    assert command == "garuda web --max-permission yolo"
    assert build_parser().parse_args(command.split()[1:]).max_permission == "yolo"
