"""The GitHub Action: its self-test's fake flow, and the scripts of its steps.

``.github/workflows/action-selftest.yml`` runs ``action/`` on the fixture in
``tests/fixtures/github_action/``: a fake ACP agent plays planner, coder and
reviewer, the coder fixes an off-by-one in a tiny project, the reviewer
approves and the fixture's test is the flow's check. This test runs the same
``garuda flow run`` from the command line, so a Garuda change that breaks the
self-test fails here first. The tests below it run the ``run:`` scripts of
``action/action.yml`` themselves, in a temporary HOME with a fake ``gh`` and
fake harnesses. No model, no network, no secrets.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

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


# --- the scripts of action/action.yml ------------------------------------------------

ROOT = Path(__file__).resolve().parents[1]
STEPS = {step["name"]: step for step in
         yaml.safe_load((ROOT / "action" / "action.yml").read_text())["runs"]["steps"]}
#: What `gh pr create` and `gh pr view` answer, and proof the push header is only in the environment.
FAKE_GH = """#!/bin/sh
echo "$1 $2 token=${GH_TOKEN:+set} header=$GIT_CONFIG_KEY_0" >> "$HOME/gh.log"
case "$2" in
  create) echo https://example.invalid/pull/7 ;;
  view) echo '{"number": 7, "url": "https://example.invalid/pull/7", "state": "OPEN", "headRefOid": "x"}' ;;
esac
"""


def test_no_expression_is_pasted_into_a_script():
    """A ``${{ }}`` in a ``run:`` script would let an input run commands."""
    example = yaml.safe_load((ROOT / "examples/github-action/garuda-on-label.yml").read_text())
    steps = [*STEPS.values(), *example["jobs"]["garuda"]["steps"]]
    assert [step["name"] for step in steps if "${{" in step.get("run", "")] == []


class Action:
    """Runs the steps of action.yml as the runner does: bash, a step's own env, GITHUB_OUTPUT."""

    def __init__(self, tmp_path, repo, env):
        self.home, self.repo, self.outputs = Path(env["HOME"]), repo, {}
        self.work = tmp_path / "work"
        self.work.mkdir()
        venv, bin_dir = self.home / ".garuda-action/venv/bin", self.home / ".garuda-action/bin"
        venv.mkdir(parents=True)
        bin_dir.mkdir()
        python = shlex.quote(sys.executable)
        # -I would also drop PYTHONPATH, which may be how this checkout is imported.
        self._script(venv / "python", f'[ "$1" = -I ] && shift\nexec {python} -P "$@"')
        self._script(bin_dir / "garuda", f'exec {python} -P -m garuda.interfaces.main "$@"')
        self.env = {**env, "GITHUB_WORKSPACE": str(repo), "WORK_DIR": str(self.work),
                    "PYTHONPATH": str(ROOT),
                    "PATH": f"{bin_dir}{os.pathsep}{env['PATH']}",
                    "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")}

    @staticmethod
    def _script(path, body):
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def step(self, name, **env):
        script, output = STEPS[name]["run"], self.work / "github-output"
        output.write_text("")
        done = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                              cwd=self.repo, capture_output=True, text=True, timeout=240,
                              env={**self.env, "GITHUB_OUTPUT": str(output), **env})
        self.outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
        return done

    def configure(self, **env):
        return self.step("Configure Garuda", **{
            "HARNESS": "claude", "FLOW": "plan-build-review", "MODEL": "", "REVIEWER_MODEL": "",
            "CONFIG_PATH": "", "PUBLISH": "true", "PROTECTIONS": "true", **env})

    def read(self, name):
        return yaml.safe_load((self.home / ".agent" / name).read_text())


@pytest.fixture
def action(tmp_path, selftest):
    repo, env = selftest
    bin_dir = Path(env["PATH"].split(os.pathsep)[0])
    for name in ("claude", "claude-agent-acp", "codex", "codex-acp"):
        Action._script(bin_dir / name, "exit 0")
    (bin_dir / "gh").write_text(FAKE_GH)
    (bin_dir / "gh").chmod(0o755)
    return Action(tmp_path, repo, env)


def test_action_runs_the_flow_and_opens_the_pull_request(action, tmp_path):
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    _git(action.repo, "remote", "add", "origin", str(remote))
    # A repository file named like a module must not be imported by the Action's own scripts.
    (action.repo / "json.py").write_text("raise SystemExit('imported from the repository')\n")
    (action.repo / "garuda.yaml.ci").write_text((FIXTURE / "garuda.yaml").read_text())
    _git(action.repo, "add", "-A")
    _git(action.repo, "commit", "-qm", "more files")

    done = action.configure(HARNESS="none", CONFIG_PATH="garuda.yaml.ci")
    assert done.returncode == 0, done.stdout + done.stderr
    # The check finds the job's own python, not the one Garuda runs on.
    check = f"{CHECK} && ! command -v python3 | grep -q garuda-action"
    done = action.step("Run the flow", FLOW="plan-build-review", CHECK=check,
                       TASK="-t `touch pwned` $(touch pwned) fix total()")
    ran = action.outputs
    assert (ran["state"], ran["exit-code"]) == ("completed", "0"), done.stdout + done.stderr
    assert not (action.repo / "pwned").exists()
    done = action.step("Read the verification", FLOW_ID=ran["flow-id"])
    assert action.outputs == {"verification": "passed", "stop-code": ""}, done.stderr
    done = action.step("Export the trajectory", FLOW_ID=ran["flow-id"])
    assert done.returncode == 0, done.stderr
    done = action.step("Publish the pull request", FLOW_ID=ran["flow-id"], BASE="", TITLE="",
                       GH_TOKEN="not-a-token", SERVER_URL="https://example.invalid")
    assert action.outputs == {"pr-number": "7", "pr-url": "https://example.invalid/pull/7",
                              "code": ""}, done.stdout + done.stderr
    assert "header=http.https://example.invalid/.extraheader" in (action.home / "gh.log").read_text()
    branches = subprocess.run(["git", "-C", str(remote), "branch"], capture_output=True, text=True)
    assert f"garuda/{ran['flow-id']}" in branches.stdout


def test_action_configures_claude_with_two_models(action):
    done = action.configure()
    assert done.returncode == 0, done.stdout + done.stderr
    roles = action.read("garuda.yaml")["roles"]
    assert (roles["coder"]["model_id"], roles["reviewer"]["model_id"]) == ("sonnet", "opus")
    settings = action.read("settings.yaml")
    assert settings["publish"] == {"enabled": True}
    assert settings["flows"] == {"protections": True}


def test_action_configures_codex_without_docker(action):
    """`garuda init` proposes Docker-confined roles on Codex; a runner has no such image."""
    done = action.configure(HARNESS="codex", MODEL="model-a", REVIEWER_MODEL="model-b",
                            PATH=_without_claude(action))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "workspace.readonly_unenforced" not in done.stdout.split("[garuda] next:")[1]
    config = action.read("garuda.yaml")
    assert {role["harness"] for role in config["roles"].values()} == {"codex"}
    assert "no-edits" not in str(config)
    assert config["roles"]["reviewer"]["harness_mode"] == "read-only"
    assert config["roles"]["reviewer"]["model_id"] == "model-b"


def _without_claude(action):
    bin_dir = Path(action.env["PATH"].split(os.pathsep)[1])
    (bin_dir / "claude-agent-acp").unlink()
    return os.pathsep.join([*action.env["PATH"].split(os.pathsep)[:2], "/usr/bin", "/bin"])


def test_action_turns_on_orchestrate_for_a_flow_that_needs_it(action):
    done = action.configure(FLOW="orchestrate")
    assert done.returncode == 0, done.stdout + done.stderr
    assert action.read("settings.yaml")["flows"] == {"protections": True, "orchestrate": True}
    assert "no-edits" not in str(action.read("garuda.yaml")["flows"]["orchestrate"])


@pytest.mark.parametrize("env, message", [
    ({"FLOW": "plan-only"}, "has no review"),
    ({"MODEL": "", "REVIEWER_MODEL": "sonnet"}, "must differ"),
    ({"HARNESS": "codex"}, "set both model and reviewer-model"),
    ({"CONFIG_PATH": "missing.yaml"}, "config file not found"),
])
def test_action_refuses_before_any_agent_runs(action, env, message):
    done = action.configure(**env)
    assert done.returncode != 0
    assert re.search(rf"^::error title=Garuda::.*{message}", done.stdout, re.M), done.stdout


@pytest.mark.parametrize("before", [None, '{"model": "x", "env": {"A": "1"}}'])
def test_action_stores_the_claude_credential_and_puts_the_old_file_back(action, before):
    target = action.home / ".claude" / "settings.json"
    if before is not None:
        target.parent.mkdir()
        target.write_text(before)
    key = "test-" + "credential"
    done = action.step("Store the harness credential", HARNESS="claude", GARUDA_OPENAI_API_KEY="",
                       GARUDA_ANTHROPIC_API_KEY=key, GARUDA_CLAUDE_CODE_OAUTH_TOKEN="")
    assert done.returncode == 0, done.stderr
    assert key not in done.stdout + done.stderr
    assert json.loads(target.read_text())["env"]["ANTHROPIC_API_KEY"] == key
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    done = action.step("Remove the harness credential")
    assert done.returncode == 0, done.stderr
    assert (target.read_text() if target.exists() else None) == before
    assert not any(key in path.read_text() for path in action.work.iterdir() if path.is_file())
