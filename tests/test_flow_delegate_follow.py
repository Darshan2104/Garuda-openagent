"""`garuda flow publish` and `garuda flow follow` on a flow whose reviewed step is a
delegate step with ``mode: edit`` (#1136, #1139), through the real CLI.

A follow round is a new flow of the same name in the origin flow's worktree, so
the step's first attempt in it starts with no earlier attempt to block it, and
its lead gets the pull request feedback; the workers and the reviewer do not.
A fake ``gh`` and a local bare remote stand in for GitHub; a stub launcher for
every agent. No model and no network.
"""

import json
import uuid
from pathlib import Path

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows.engine import StepResult
from tests.test_flow_publish import (
    LOG_MARKER,
    TOKEN,
    _failing_check,
    _follow,
    _follow_record,
    _git_out,
    _publish,
    _remote_head,
    _run,
    _settings,
)
from tests.test_flow_publish import fake_gh as _fake_gh_fixture
from tests.test_flow_publish import repo as _repo_fixture
from tests.test_flow_review import APPROVE
from tests.test_flows import _block

repo, fake_gh = _repo_fixture, _fake_gh_fixture

FLOW = ("version: 1\n"
        "approvals: {parallel_edits: true}\n"
        "roles:\n"
        "  lead: {harness: claude, permissions: smart}\n"
        "  coder: {harness: codex, permissions: auto}\n"
        "  reviewer: {harness: native, model_id: r/1, write_policy: no-edits}\n"
        "flows:\n  split:\n    isolation: worktree\n    steps:\n"
        "      - id: build\n"
        "        delegate: {mode: edit, lead: lead, worker: coder, max_workers: 2}\n"
        "        outputs: [notes, patch]\n"
        "        review: {by: reviewer, max_rounds: 0}\n"
        "      - {id: review, role: reviewer, write_policy: no-edits, inputs: [patch], "
        "outputs: [review]}\n")
TASKS = json.dumps([{"id": "a", "objective": "fix the total", "output_format": "notes",
                     "paths": ["a.txt"], "boundaries": "only a.txt"}])


class Agents:
    """The lead splits off one task for ``a.txt``; its worker writes the next of
    ``contents``; the reviewer approves."""

    def __init__(self, contents=("b\n", "c\n")):
        self.contents = list(contents)
        self.launches = []

    async def __call__(self, launch):
        self.launches.append(launch)
        label = launch.step_id.partition(":")[2]
        if label == "lead-1":
            text = _block("tasks", TASKS)
        elif label == "lead-2":
            text = _block("summary", "a.txt fixed")
        elif label == "r1-a":
            (Path(launch.workspace) / "a.txt").write_text(self.contents.pop(0))
            text = _block("notes", "edited a.txt")
        else:
            text = _block("review", APPROVE)
        return StepResult(str(uuid.uuid4()), True, text)

    def prompts(self, step_id):
        return [launch.prompt for launch in self.launches if launch.step_id == step_id]


def test_a_follow_round_gives_the_feedback_to_the_lead_only_and_publishes_its_work(
        repo, tmp_path, fake_gh, monkeypatch, capsys):
    _settings()
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(FLOW)
    agents = Agents()
    monkeypatch.setattr("garuda.flows.launch.launch_step", agents)
    code, out = _run(monkeypatch, capsys, "flow", "run", "split", "-t", "fix the total",
                     "--workspace", str(repo))
    assert code == 0, out
    flow_id = json.loads(next(line for line in out.splitlines()
                              if line.startswith("{")))["flow_session"]
    code, out = _publish(monkeypatch, capsys, repo, flow_id, "--yes")
    assert code == 0, out
    first = _remote_head(tmp_path, f"garuda/{flow_id}")
    assert _git_out(repo, "show", f"{first}:a.txt") == "b"
    assert not any(LOG_MARKER in p for p in agents.prompts("build:lead-1"))
    _failing_check(fake_gh, "AssertionError: 3 != 6")

    code, out = _follow(monkeypatch, capsys, repo, flow_id)

    assert code == 0, out
    record = _follow_record(flow_id)
    assert [r["status"] for r in record["rounds"]] == ["published"]
    round_meta = SessionStore().load_meta(record["rounds"][0]["flow"])
    assert round_meta["flow_follow"] == {"origin": flow_id, "round": 1}
    # The round's lead got the failing check and its log tail, fenced and redacted.
    lead = agents.prompts("build:lead-1")[-1]
    start = lead.index("<pull-request-feedback")
    end = lead.index("</pull-request-feedback fence=")
    assert f"| {LOG_MARKER}" in lead[start:end] and "| Required check failed: tests" in lead
    assert TOKEN not in lead
    # No worker and no reviewer saw it.
    for launch in agents.launches:
        if not launch.step_id.startswith("build:lead-"):
            assert "MARKER-7f3a" not in launch.prompt, launch.step_id
    # The round's work was applied once and pushed on top of the first commit.
    second = _remote_head(tmp_path, f"garuda/{flow_id}")
    assert second != first and _git_out(repo, "rev-parse", f"{second}^") == first
    assert _git_out(repo, "show", f"{second}:a.txt") == "c"
