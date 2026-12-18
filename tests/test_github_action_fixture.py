"""The GitHub Action self-test's fake flow, without the Action.

``.github/workflows/action-selftest.yml`` runs ``action/`` on the fixture in
``tests/fixtures/github_action/``: a fake ACP agent plays planner, coder and
reviewer, the coder fixes an off-by-one in a tiny project, the reviewer
approves and the fixture's test is the flow's check. This test runs the same
``garuda flow run`` from the command line, so a Garuda change that breaks the
self-test fails here first. No model, no network, no secrets.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="checked flows require Linux")

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "github_action"
#: The check the workflow passes as the Action's ``check`` input.
CHECK = "python3 -B -m unittest -q check_calc"
GIT_ID = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
          "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, **GIT_ID})


@pytest.fixture
def selftest(tmp_path):
    """A HOME set up as the workflow sets it, and the fixture project as a git repository."""
    home = tmp_path / "home"
    (home / ".agent").mkdir(parents=True)
    shutil.copy(FIXTURE / "garuda.yaml", home / ".agent" / "garuda.yaml")
    shutil.copy(FIXTURE / "settings.yaml", home / ".agent" / "settings.yaml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    agent = bin_dir / "garuda-selftest-acp"
    shutil.copy(FIXTURE / "fake_acp_agent.py", agent)
    agent.chmod(agent.stat().st_mode | stat.S_IXUSR)
    repo = tmp_path / "repo"
    shutil.copytree(FIXTURE / "project", repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    env = {**os.environ, **GIT_ID, "HOME": str(home),
           "PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")]),
           # The settings file the workflow writes, not the test suite's isolated one.
           "GARUDA_GLOBAL_SETTINGS": str(home / ".agent" / "settings.yaml")}
    return repo, env


def _garuda(env, cwd, *args):
    return subprocess.run([sys.executable, "-m", "garuda.interfaces.main", *args], cwd=cwd,
                          env=env, capture_output=True, text=True, timeout=240)


def test_fixture_check_fails_before_the_fix(selftest):
    repo, env = selftest
    out = subprocess.run(CHECK.split(), cwd=repo, env=env, capture_output=True, text=True)
    assert out.returncode != 0, out.stderr


def test_fake_flow_fixes_the_bug_and_passes_its_check(selftest):
    repo, env = selftest
    run = _garuda(env, repo, "flow", "run", "plan-build-review", "-t",
                  "Fix the off-by-one in total() so the tests pass",
                  "--isolation", "worktree", "--check", CHECK)
    assert run.returncode == 0, run.stdout + run.stderr
    last = json.loads(run.stdout.strip().splitlines()[-1])
    assert last["state"] == "completed", run.stdout + run.stderr
    shown = _garuda(env, repo, "flow", "show", last["flow_session"], "--json")
    assert shown.returncode == 0, shown.stderr
    flow = json.loads(shown.stdout)
    assert flow["state"] == "completed"
    assert flow["verification"]["status"] == "passed"
    assert flow["review"]["status"] == "review_approved"
    assert [r["candidate"]["changed"] for r in flow["review"]["history"]] == [["calc.py"]]
    # The work is in the flow's worktree; the checkout the flow started from is unchanged.
    assert "range(1, n)" in (repo / "calc.py").read_text()
    worktree = Path(flow["workspace"])
    assert worktree != repo
    assert "range(1, n + 1)" in (worktree / "calc.py").read_text()
