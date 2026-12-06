"""garuda.yaml ``sessions.isolation`` is the default for ``garuda run --isolation``."""

import argparse
import os
import subprocess

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.interfaces import main
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.types import ToolCall
from garuda.workspace import snapshot_proto as snap


def _git(repo, *args):
    env = {**os.environ, **snap.IDENTITY, "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "app.txt").write_text("one\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


def _configure(isolation: str) -> None:
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump({"version": 1, "sessions": {"isolation": isolation}}))
    # The user's own agent: a script model has no evidence for the completion verifier.
    agents = gy.user_path().parent / "agents"
    agents.mkdir(exist_ok=True)
    (agents / "quick.yaml").write_text(
        "name: quick\nmax_turns: 2\nenable_verifier: false\npermission_mode: smart\n"
        "tools: [task_complete]\ntool_rules: {task_complete: allow}\n")


def _script() -> ScriptModel:
    return ScriptModel([ModelResponse(content=None, tool_calls=[
        ToolCall(id="1", name="task_complete", arguments={"summary": "done"})])])


def _args(*argv):
    args = main.build_parser().parse_args(["run", "--agent", "quick", "-t", "do it", *argv])
    args.model = _script()
    return args


def _main(monkeypatch, capsys, *argv):
    from garuda.model import factory

    # A run the refusal fails to stop gets a script model, never a provider.
    monkeypatch.setitem(factory._registry, "litellm", lambda *a, **kw: _script())
    monkeypatch.setattr("sys.argv", ["garuda", *argv, "--agent", "quick"])
    with pytest.raises(SystemExit) as exited:
        main.main()
    captured = capsys.readouterr()
    return exited.value.code, captured.out + captured.err


async def test_the_configured_isolation_is_the_run_default(repo):
    _configure("worktree")
    args = _args("--workspace", str(repo))
    assert args.isolation is None  # omitted: garuda.yaml decides
    assert await main.run_task_guarded(args) == 0
    (meta,) = SessionStore().list_sessions()
    assert meta["isolation"] == "worktree" and meta["branch"].startswith("garuda/")
    assert meta["worktree"] and os.path.realpath(meta["worktree"]) != os.path.realpath(repo)


async def test_an_explicit_flag_wins_over_the_configured_isolation(repo):
    _configure("worktree")
    assert await main.run_task_guarded(_args("--workspace", str(repo), "--isolation", "shared")) == 0
    (meta,) = SessionStore().list_sessions()
    assert meta.get("isolation", "shared") == "shared" and not meta.get("worktree")


async def test_without_the_setting_a_run_stays_shared(repo):
    _configure("shared")
    gy.user_path().write_text(gy.dump({"version": 1}))
    args = _args("--workspace", str(repo))
    assert await main.run_task_guarded(args) == 0
    assert args.isolation == "shared" and not hasattr(args, "isolation_source")


def test_a_resumed_session_takes_no_default():
    resolved = gy.Resolved(config={"version": 1, "sessions": {"isolation": "worktree"}})
    args = argparse.Namespace(isolation=None, resume="latest")
    main.apply_isolation_default(args, resolved)
    assert args.isolation == "shared" and not hasattr(args, "isolation_source")
    args = argparse.Namespace(isolation=None, resume=None)
    main.apply_isolation_default(args, resolved)
    assert (args.isolation, args.isolation_source) == ("worktree", "garuda.yaml sessions.isolation")


def test_a_no_edits_run_refuses_the_configured_worktree_by_name(repo, monkeypatch, capsys):
    _configure("worktree")
    code, out = _main(monkeypatch, capsys, "run", "-t", "x", "--workspace", str(repo),
                      "--no-edits")
    assert code == 2
    assert "config.conflict: sessions.isolation:" in out and "garuda.yaml" in out
    assert "--isolation shared" in out
    assert not SessionStore().list_sessions()


def test_a_context_fork_refuses_the_configured_worktree_by_name(repo, monkeypatch, capsys):
    _configure("worktree")
    code, out = _main(monkeypatch, capsys, "run", "-t", "x", "--workspace", str(repo),
                      "--fork", "some-session", "--fork-at", "0")
    assert code == 2
    assert "context fork cannot combine" in out and "garuda.yaml sessions.isolation" in out


def test_a_non_local_workspace_refuses_the_configured_worktree_by_name(
        repo, monkeypatch, capsys):
    _configure("worktree")
    code, out = _main(monkeypatch, capsys, "run", "-t", "x", "--workspace", str(repo),
                      "--workspace-kind", "docker")
    assert code == 2
    assert "worktree.unsupported_kind" in out and "garuda.yaml sessions.isolation" in out


async def test_a_worktree_that_cannot_be_made_names_the_setting(tmp_path, capsys):
    _configure("worktree")
    plain = tmp_path / "plain"
    plain.mkdir()
    _git(plain, "init", "-q", "-b", "main")  # no commit: no worktree can be made
    assert await main.run_task_guarded(_args("--workspace", str(plain))) == 2
    err = capsys.readouterr().err
    assert "worktree.no_commit" in err and "garuda.yaml sessions.isolation" in err


def test_a_queued_run_freezes_the_configured_isolation(repo, monkeypatch, capsys):
    from garuda.interfaces import bg_sessions

    _configure("worktree")
    launched = []
    monkeypatch.setattr(bg_sessions, "launch", lambda args: launched.append(args) or "s-1")
    args = main.build_parser().parse_args(["run", "--bg", "-t", "x", "--workspace", str(repo)])
    assert main.run_background(args) == 0
    (frozen,) = launched
    assert frozen.isolation == "worktree"
    assert bg_sessions._jsonable(frozen)["isolation_source"] == "garuda.yaml sessions.isolation"
