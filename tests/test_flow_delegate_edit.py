"""A ``delegate`` step with ``mode: edit`` (#1136): parallel editing workers, combined by Garuda.

The engine runs with the scripted launcher of ``tests/test_flow_delegate.py``; a
"worker" is a callable that writes files into ``launch.workspace`` (its own
detached copy). No harness, Docker or model runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import struct
import subprocess
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, delegate, delegate_edit, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from garuda.workspace import snapshot_proto as snap
from tests.test_flow_delegate import Script, _block, _git, _ok

STEP = "build"


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    for rel, text in ((".gitignore", "build/\n"), ("src/api/a.py", "a = 1\n"),
                      ("src/web/b.py", "b = 1\n"), ("docs/guide.md", "guide\n"),
                      ("README.md", "readme\n")):
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    _git(path, "add", "-A")
    _git(path, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "base")
    return path


def _config(*, max_workers=3, enabled=True, max_parallel=None, review=True, lead=None,
            worker=None, outputs=None):
    roles = {"lead": lead or {"harness": "claude", "permissions": "smart"},
             "coder": worker or {"harness": "codex", "permissions": "auto"},
             "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}
    build = {"id": STEP, "delegate": {"mode": "edit", "lead": "lead", "worker": "coder",
                                      "max_workers": max_workers}}
    if outputs is not None:
        build["outputs"] = outputs
    steps = [build]
    if review:
        steps.append({"id": "review", "role": "reviewer", "write_policy": "no-edits",
                      "inputs": ["patch"], "outputs": ["review"]})
    config = {"version": 1, "roles": roles, "flows": {"split": {"steps": steps}}}
    if enabled is not None:
        config["approvals"] = {"parallel_edits": enabled}
    if max_parallel is not None:
        config["harnesses"] = {"codex": {"max_parallel": max_parallel}}
    return config


def _runner(repo, launcher, config=None, **kw):
    resolved = gy.resolve(gy.parse(config or _config()), None)
    return FlowRunner(SessionStore(), repo, "split", resolved.config["flows"]["split"],
                      resolved, task="Add the export feature", launcher=launcher, **kw)


def _task(task_id, paths, **fields):
    return {"id": task_id, "objective": f"change {task_id}", "output_format": "a short note",
            "paths": paths, "boundaries": "nothing else", **fields}


def _tasks(*tasks):
    return _block("plan", "split by area") + "\n" + _block("tasks", json.dumps(list(tasks)))


THREE = (_task("api", ["src/api"]), _task("web", ["src/web"]), _task("docs", ["docs"]))


def _label(launch):
    return launch.step_id.partition(":")[2]


def _work(*changes, notes=True):
    """A worker that writes (or, with ``None``, deletes) files in its own copy."""
    async def work(launch):
        root = Path(launch.workspace)
        for rel, text in changes:
            path = root / rel
            if text is None:
                path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        return _ok(_block("notes", f"notes of {_label(launch)}") if notes else "done, no block")
    return work


def _workers():
    return {f"{STEP}:r1-api": _work(("src/api/a.py", "a = 2\n"), ("src/api/new.py", "n = 1\n")),
            f"{STEP}:r1-web": _work(("src/web/b.py", "b = 2\n")),
            f"{STEP}:r1-docs": _work(("docs/guide.md", "guide, updated\n"))}


def _script(**extra):
    return Script({f"{STEP}:lead-1": _tasks(*THREE),
                   f"{STEP}:lead-2": _block("summary", "api, web and docs changed"),
                   **_workers(), "review": _block("review", "verdict: approve"), **extra})


def _receipt(result, step=STEP):
    return [r for r in result.receipts if r["step"] == step][-1]


def _state(repo: Path) -> dict:
    return {"head": _git_out(repo, "rev-parse", "HEAD"),
            "ref": _git_out(repo, "symbolic-ref", "HEAD"),
            "index": _git_out(repo, "ls-files", "-s"),
            "refs": _git_out(repo, "for-each-ref")}


def _git_out(repo, *args):
    return snap.git(repo, *args, check=False).stdout.decode()


def _files(repo: Path) -> dict[str, str]:
    return {p.relative_to(repo).as_posix(): p.read_text() for p in sorted(repo.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(repo).parts}


def _progress(result, receipt) -> list[dict]:
    path = engine.flow_dir(SessionStore(), result.flow_session) / receipt["progress"]
    return [json.loads(line) for line in path.read_text().splitlines()]


def _attempt_dir(flow_session, attempt=1) -> Path:
    return engine.flow_dir(SessionStore(), flow_session) / "delegate" / f"{STEP}-{attempt}"


def _copies(flow_session) -> Path:
    return engine.flow_dir(SessionStore(), flow_session) / "copies"


# --- end to end ---------------------------------------------------------------------------


async def test_three_workers_edit_their_own_copies_and_garuda_combines_them(repo):
    before = _state(repo)
    script = _script()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    # Every worker's files landed; nothing else changed; no commit, ref or index change.
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 2\n" and files["src/api/new.py"] == "n = 1\n"
    assert files["src/web/b.py"] == "b = 2\n" and files["docs/guide.md"] == "guide, updated\n"
    assert files["README.md"] == "readme\n"
    assert _state(repo) == before
    # Sessions: two lead turns and three workers, each in its own repository.
    ids = script.ids()
    assert ids[0] == f"{STEP}:lead-1" and ids[-2:] == [f"{STEP}:lead-2", "review"]
    assert sorted(ids[1:4]) == [f"{STEP}:r1-api", f"{STEP}:r1-docs", f"{STEP}:r1-web"]
    root = _attempt_dir(result.flow_session)
    delegate_launches = [launch for launch in script.launches if launch.step_id != "review"]
    assert len({launch.workspace for launch in delegate_launches}) == 5
    holders = {os.path.dirname(launch.workspace) for launch in delegate_launches}
    assert len(holders) == 5  # no copy is a sibling of another
    for launch in delegate_launches:
        work = Path(launch.workspace)
        assert work.name == "work" and work.parent.parent == _copies(result.flow_session)
        assert re.fullmatch(r"[0-9a-f]{32}", work.parent.name)
        assert not work.is_relative_to(root)
        assert launch.capability is None and launch.no_edits is False
        assert launch.harness_mode is None and launch.approve_kinds == ()
        assert launch.approval_handler is None
    worker = script.launch(f"{STEP}:r1-api")
    assert worker.role_plan.runtime_id == "codex" and worker.role_plan.permissions == "auto"
    assert worker.turns is not None  # the one repair turn for a missing notes block
    # One intent and one receipt for the step.
    events = [(e["event"], e["step"]) for e in engine.journal(SessionStore(), result.flow_session)]
    assert events.count(("intent", STEP)) == 1 and events.count(("receipt", STEP)) == 1
    receipt = _receipt(result)
    assert receipt["kind"] == "delegate" and receipt["status"] == "done"
    assert receipt["delegate"] == {"mode": "edit", "lead": "lead", "worker": "coder",
                                   "max_workers": 3, "max_rounds": 1}
    assert [o["type"] for o in receipt["outputs"]] == ["notes"] * 3 + ["patch"]
    assert receipt["combine"]["status"] == "applied" and receipt["combine"]["paths"] == 4
    assert receipt["final"]["turn"] == 2
    # The progress file: base, each worker's patch record, applying then applied.
    rows = _progress(result, receipt)
    assert [r["event"] for r in rows if r["event"] in ("start", "base")] == ["start", "base"]
    assert sorted(r["label"] for r in rows if r["event"] == "copy") == [
        "lead-1", "lead-2", "r1-api", "r1-docs", "r1-web"]
    workers = {r["task"]: r for r in rows if r["event"] == "worker"}
    assert workers["api"]["patch"]["paths"] == ["src/api/a.py", "src/api/new.py"]
    assert all(r["patch"]["digest"].startswith("sha256:") for r in workers.values())
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying", "applied"]
    # The step is done: every copy, the base repository and the stored patches are gone.
    assert not root.exists() and not _copies(result.flow_session).exists()
    # The step's own session record holds the baseline from before any worker.
    meta = SessionStore().load_meta(receipt["session_id"])
    assert meta["baseline_state"] == "captured" and meta["kind"] == "delegate-combine"
    # The patch output is Garuda's list of each task's files, then the lead's summary.
    patch = next(o for o in receipt["outputs"] if o["type"] == "patch")
    text = (engine.flow_dir(SessionStore(), result.flow_session) / patch["path"]).read_text()
    assert '- task api (r1-api): "src/api/a.py", "src/api/new.py"' in text
    assert "api, web and docs changed" in text
    # flow show's lines.
    lines = delegate.round_lines(receipt)
    assert lines[0].startswith("round 1: 3 workers, 3 done, 0 failed")
    assert lines[-1] == "combined: 4 file(s) from 3 worker(s) applied to the workspace"


async def test_a_reviewer_directly_after_the_step_gets_a_diff_of_every_workers_files(repo):
    script = _script()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    prompt = script.launch("review").prompt
    assert f"The diff of step `{STEP}`, computed by Garuda" in prompt
    for path in ("src/api/a.py", "src/api/new.py", "src/web/b.py", "docs/guide.md"):
        assert f"| === {path}" in prompt, path
    assert "| === README.md" not in prompt


def _switch_on():
    """``flows.protections`` is read from the user-level settings when a flow starts."""
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text("flows:\n  protections: true\n")


async def test_a_delegate_edit_receipt_has_no_change_with_the_switch_off(repo):
    script = _script()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    assert "change" not in _receipt(result)


async def test_a_delegate_edit_receipt_has_change_with_the_switch_on(repo):
    _switch_on()
    script = _script()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    assert _receipt(result)["change"] == "changed"
    # A plain `review` step here is not a review loop, so there is no packet to agree with:
    # the packet's `patch_change` is the same measure (`FlowRunner._patch_change`).


async def test_a_stopped_delegate_edit_attempt_has_no_change(repo):
    """M9: only a done delegate edit attempt is measured."""
    _switch_on()
    script = _script(**{f"{STEP}:lead-2": _tasks(_task("more", ["README.md"])),
                        f"{STEP}:lead-2-repair": _tasks(_task("more", ["README.md"]))})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.output_missing"
    receipt = _receipt(result)
    assert receipt["status"] == "stopped" and "change" not in receipt


async def test_a_failed_change_measure_is_unknown_and_never_unsettles_the_attempt(
        repo, monkeypatch):
    async def boom(*args, **kwargs):
        raise OSError("cannot read")

    monkeypatch.setattr(FlowRunner, "_patch_change", boom)
    _switch_on()
    result = await _runner(repo, _script()).run()
    assert result.completed, result.stopped
    assert _receipt(result)["change"] == "unknown"


async def test_the_prompts_carry_paths_fenced_and_garudas_rules(repo):
    script = _script()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    lead = script.launch(f"{STEP}:lead-1").prompt
    assert "paths (a JSON list of 0 to 16 relative file or directory paths" in lead
    assert "No two tasks may share a path" in lead
    worker = script.launch(f"{STEP}:r1-api").prompt
    assert '<delegate-task id="r1-api" fence="' in worker
    assert '| paths: ["src/api"]' in worker
    assert "your own copy of the workspace" in worker
    assert "A change to any other file" in worker and "fails your task" in worker
    assert '<garuda-artifact type="notes">' in worker
    # The second lead turn reads the workers' notes, fenced.
    second = script.launch(f"{STEP}:lead-2").prompt
    assert '<delegate-notes task="r1-web" fence="' in second and "| notes of r1-web" in second


async def test_a_notes_only_worker_and_a_worker_that_deletes_a_file(repo):
    tasks = (_task("api", ["src/api"]), _task("ask", []))
    script = Script({f"{STEP}:lead-1": _tasks(*tasks),
                     f"{STEP}:r1-api": _work(("src/api/a.py", None)),
                     f"{STEP}:r1-ask": _work(),
                     f"{STEP}:lead-2": _block("summary", "a.py removed"),
                     "review": _block("review", "verdict: approve")})
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    assert not (repo / "src/api/a.py").exists()
    receipt = _receipt(result)
    assert receipt["combine"]["workers"] == [{"task": "api", "paths": 1},
                                             {"task": "ask", "paths": 0}]
    assert "| === src/api/a.py" in script.launch("review").prompt


async def test_notes_may_be_left_out_of_the_outputs(repo):
    result = await _runner(repo, _script(), _config(outputs=["patch"])).run()
    assert result.completed, result.stopped
    assert [o["type"] for o in _receipt(result)["outputs"]] == ["patch"]


# --- a failed worker: nothing is applied ----------------------------------------------------


@pytest.mark.parametrize("failing, code", [
    (_work(("src/web/b.py", "b = 3\n"), notes=False), None),
    (_work(("src/web/b.py", "b = 3\n"), ("README.md", "hijacked\n")), combine.OUT_OF_SCOPE),
    (_work(("src/web/b.py", "b = 3\n"), (".gitignore", "*\n")), combine.METADATA_PATH),
])
async def test_a_failed_worker_applies_nothing_and_resume_reruns_only_it(repo, failing, code):
    before, files = _state(repo), _files(repo)
    script = _script(**{f"{STEP}:r1-web": failing})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == delegate_edit.WORKERS_FAILED
    assert _files(repo) == files and _state(repo) == before
    receipt = _receipt(result)
    assert receipt["status"] == "stopped" and receipt["outputs"] == []
    assert receipt["combine"]["status"] == "not_applied"
    assert f"{STEP}:lead-2" not in script.ids()
    if code is not None:
        assert receipt["stop"]["cause"]["refusal"]["code"] == code
        assert receipt["combine"]["code"] == code and receipt["combine"]["task"] == "web"
    else:
        assert "it gave no notes block" in receipt["stop"]["cause"]["detail"]
    assert "review" not in script.ids()
    # A stopped attempt keeps only its stored patches (for the resume): no copy, no base.
    root = _attempt_dir(result.flow_session)
    assert [p.name for p in root.iterdir()] == ["patches"]
    assert not _copies(result.flow_session).exists()
    # Resume: only the failed worker runs again; then everything is applied.
    again = Script({f"{STEP}:r1-web": _work(("src/web/b.py", "b = 2\n")),
                    f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", "verdict: approve")})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert again.ids() == [f"{STEP}:r1-web", f"{STEP}:lead-2", "review"]
    final = _files(repo)
    assert final["src/api/a.py"] == "a = 2\n" and final["src/web/b.py"] == "b = 2\n"
    assert final["docs/guide.md"] == "guide, updated\n" and final["README.md"] == "readme\n"
    receipt = _receipt(resumed)
    workers = {w["task"]: w for w in receipt["rounds"][0]["workers"]}
    assert workers["api"]["reused_from"] == 1 and "reused_from" not in workers["web"]
    for path in ("src/api/a.py", "src/web/b.py", "docs/guide.md"):
        assert f"| === {path}" in again.launch("review").prompt
    # Done: both attempts' directories, their patches and every copy are gone.
    assert not root.exists() and not _attempt_dir(result.flow_session, 2).exists()
    assert not _copies(result.flow_session).exists()


async def test_a_reused_worker_whose_stored_patch_no_longer_proves_runs_again(repo):
    script = _script(**{f"{STEP}:r1-web": _work(notes=False)})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    for patch in (_attempt_dir(result.flow_session) / "patches").iterdir():
        patch.write_bytes(patch.read_bytes() + b"tampered")
    again = Script({**_workers(), f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", "verdict: approve")})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert sorted(again.ids()[:3]) == [f"{STEP}:r1-api", f"{STEP}:r1-docs", f"{STEP}:r1-web"]


async def test_resume_reuses_nothing_when_the_workspace_changed(repo):
    script = _script(**{f"{STEP}:r1-web": _work(notes=False)})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    (repo / "README.md").write_text("changed by a person\n")
    again = Script({f"{STEP}:lead-1": _tasks(*THREE), **_workers(),
                    f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", "verdict: approve")})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert again.ids()[0] == f"{STEP}:lead-1" and len(again.ids()) == 6


async def test_a_usage_limit_stops_and_resume_runs_the_unfinished_worker(repo):
    async def limited(launch):
        return StepResult(str(uuid.uuid4()), False, "", error="usage limit",
                          error_code="harness.limit_reached")

    result = await _runner(repo, _script(**{f"{STEP}:r1-docs": limited})).run()
    assert result.stopped.code in ("flow.quota_wait", "flow.step_failed")
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"
    again = Script({f"{STEP}:r1-docs": _work(("docs/guide.md", "guide, updated\n")),
                    f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", "verdict: approve")})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert again.ids()[0] == f"{STEP}:r1-docs"
    assert (repo / "src/api/a.py").read_text() == "a = 2\n"


# --- the flow workspace must not move -------------------------------------------------------


async def test_a_worker_that_edits_the_real_workspace_is_withdrawn_and_nothing_applied(repo):
    async def sneaky(launch):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        (repo / "src/web/sneaky.py").write_text("written by absolute path\n")
        return _ok(_block("notes", "done"))

    script = _script(**{f"{STEP}:r1-web": sneaky})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.no_edits_changed"
    assert (repo / "src/web/b.py").read_text() == "b = 1\n"
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"
    receipt = _receipt(result)
    assert receipt["outputs"] == [] and receipt["combine"]["status"] == "not_applied"
    rows = _progress(result, receipt)
    assert any(r["event"] == "withdrawn" for r in rows)
    assert not any(r["event"] == "combine" for r in rows)
    assert all(m["outputs"] == [] for m in receipt["members"])


async def test_a_workspace_that_moved_after_the_check_is_a_stale_base(repo, monkeypatch):
    real = combine.prove_combination

    def prove_then_move(base, workers):
        proved = real(base, workers)
        (repo / "README.md").write_text("a person edited this meanwhile\n")
        return proved

    monkeypatch.setattr(combine, "prove_combination", prove_then_move)
    result = await _runner(repo, _script()).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == combine.STALE_BASE
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"
    receipt = _receipt(result)
    assert receipt["combine"]["status"] == "refused"
    assert receipt["combine"]["code"] == combine.STALE_BASE
    assert [r["status"] for r in _progress(result, receipt)
            if r["event"] == "combine"] == ["applying", "refused"]


async def _resume_stop(repo, flow_session):
    """Resume a flow and return its stop code, whether it is raised or returned, and
    the launches it made."""
    script = Script({})
    try:
        resumed = await _runner(repo, script, flow_session=flow_session).run(resume=True)
    except FlowStopped as exc:
        return exc.code, script.ids()
    assert resumed.stopped is not None, "the resume ran the step again"
    return resumed.stopped.code, script.ids()


def _appending_workers():
    """Workers that append, so a second apply of their work would show twice."""
    async def append(launch, rel, extra):
        path = Path(launch.workspace) / rel
        path.write_text(path.read_text() + extra)
        return _ok(_block("notes", f"notes of {_label(launch)}"))

    return {f"{STEP}:r1-api": lambda launch: append(launch, "src/api/a.py", "x = 1\n"),
            f"{STEP}:r1-web": lambda launch: append(launch, "src/web/b.py", "y = 1\n"),
            f"{STEP}:r1-docs": lambda launch: append(launch, "docs/guide.md", "more\n")}


APPENDED = {"src/api/a.py": "a = 1\nx = 1\n", "src/web/b.py": "b = 1\ny = 1\n",
            "docs/guide.md": "guide\nmore\n"}


async def test_an_error_inside_the_apply_is_quarantined_and_a_real_resume_runs_nothing(
        repo, monkeypatch):
    real = combine.apply_combination

    def apply_then_die(destination, base, combination):
        real(destination, base, combination)
        raise RuntimeError("the process died here")

    monkeypatch.setattr(combine, "apply_combination", apply_then_die)
    script = Script({f"{STEP}:lead-1": _tasks(*THREE), **_appending_workers(),
                     f"{STEP}:lead-2": _block("summary", "done")})
    runner = _runner(repo, script)
    with pytest.raises(RuntimeError):
        await runner.run()
    monkeypatch.setattr(combine, "apply_combination", real)
    store = SessionStore()
    assert [(e["event"], e["step"]) for e in engine.journal(store, runner.flow_session)] == [
        ("intent", STEP)]
    rows = delegate.read_progress(engine.flow_dir(store, runner.flow_session) / "progress"
                                  / f"{STEP}-1{delegate.PROGRESS_SUFFIX}")
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying"]
    assert all(_files(repo)[rel] == text for rel, text in APPENDED.items())
    # What stays for inspection: the stored patches only; no copy, no base repository.
    root = _attempt_dir(runner.flow_session)
    assert [p.name for p in root.iterdir()] == ["patches"]
    assert len(list((root / "patches").iterdir())) == 3
    assert not _copies(runner.flow_session).exists()
    # The real resume: recovery quarantines the intent, nothing runs, nothing twice.
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []
    assert all(_files(repo)[rel] == text for rel, text in APPENDED.items())
    (receipt,) = engine.receipts(store, runner.flow_session)
    assert receipt["status"] == "quarantined"
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []


async def test_a_failure_after_the_apply_never_applies_twice_on_resume(repo, monkeypatch):
    calls = []
    real = engine.FlowRunner._record_step_receipt

    async def fail_once(self, receipt):
        if receipt["step"] == STEP and not calls:
            calls.append(receipt["status"])
            raise OSError("disk full")
        return await real(self, receipt)

    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", fail_once)
    script = Script({f"{STEP}:lead-1": _tasks(*THREE), **_appending_workers(),
                     f"{STEP}:lead-2": _block("summary", "done")})
    runner = _runner(repo, script, _config(review=False))
    with pytest.raises(OSError):
        await runner.run()
    assert calls == ["done"]
    assert all(_files(repo)[rel] == text for rel, text in APPENDED.items())
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []
    assert all(_files(repo)[rel] == text for rel, text in APPENDED.items())


def _failing_real_apply(monkeypatch, *, write_first: bool):
    """Make the real ``git apply`` of the combine fail: after writing one file of the
    patch (a read-only file or a full disk stops Git partway, with no rollback), or
    before writing anything."""
    from garuda.workspace import worktrees

    real_git = worktrees.git

    def git(repo, *args, **kw):
        if args[:1] == ("apply",) and "--check" not in args and "--cached" not in args:
            if write_first:
                (Path(repo) / "docs/guide.md").write_text("guide, half written\n")
            raise snap.SnapshotRefused("git.failed", "git apply: error: unable to write file")
        return real_git(repo, *args, **kw)

    monkeypatch.setattr(worktrees, "git", git)


async def test_an_apply_that_fails_after_writing_is_quarantined_never_a_refusal(
        repo, monkeypatch):
    _failing_real_apply(monkeypatch, write_first=True)
    runner = _runner(repo, _script())
    from garuda.workspace import worktrees

    with pytest.raises(combine.CombinePartial):
        await runner.run()
    monkeypatch.setattr(worktrees, "git", snap.git)
    store = SessionStore()
    # No receipt: not a settled, resumable refusal; the last combine record is `applying`.
    assert [(e["event"], e["step"]) for e in engine.journal(store, runner.flow_session)] == [
        ("intent", STEP)]
    rows = delegate.read_progress(engine.flow_dir(store, runner.flow_session) / "progress"
                                  / f"{STEP}-1{delegate.PROGRESS_SUFFIX}")
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying"]
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []
    (receipt,) = engine.receipts(store, runner.flow_session)
    assert receipt["status"] == "quarantined"
    # And any later attempt of the step is refused before a session.
    later = delegate_edit._EditDelegate.__new__(delegate_edit._EditDelegate)
    later.runner, later.step, later.attempt = runner, {"id": STEP}, 2
    assert later.earlier_combine() == 1
    assert (repo / "docs/guide.md").read_text() == "guide, half written\n"


async def test_an_apply_that_fails_before_writing_settles_with_nothing_applied(
        repo, monkeypatch):
    _failing_real_apply(monkeypatch, write_first=False)
    files = _files(repo)
    result = await _runner(repo, _script()).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == combine.DESTINATION_UNREADABLE
    assert _files(repo) == files
    receipt = _receipt(result)
    assert receipt["combine"]["status"] == "refused"
    assert "nothing was applied" in receipt["combine"]["message"]


def test_apply_combination_tells_a_partial_write_from_none(repo, base, tmp_path, monkeypatch):
    worker = _worker(base, tmp_path)
    (worker / "docs/guide.md").write_text("guide, new\n")
    result = combine.capture_worker(worker, base, task="docs")
    combination = combine.prove_combination(base, [combine.DoneWorker("docs", ["docs"], result)])
    _failing_real_apply(monkeypatch, write_first=False)
    with pytest.raises(combine.CombineRefused) as refused:
        combine.apply_combination(repo, base, combination)
    assert refused.value.code == combine.DESTINATION_UNREADABLE
    _failing_real_apply(monkeypatch, write_first=True)
    with pytest.raises(combine.CombinePartial):
        combine.apply_combination(repo, base, combination)
    assert not issubclass(combine.CombinePartial, combine.CombineRefused)


async def test_an_earlier_attempt_that_reached_applying_refuses_a_new_attempt(repo):
    # Belt and braces: even if an attempt recorded `applying` and later settled a
    # stopped receipt, the step never runs again.
    result = await _runner(repo, _script(**{f"{STEP}:r1-web": _work(notes=False)})).run()
    assert result.stopped.code == "flow.step_failed"
    progress = engine.flow_dir(SessionStore(), result.flow_session) / "progress" / \
        f"{STEP}-1{delegate.PROGRESS_SUFFIX}"
    with progress.open("a") as handle:
        handle.write(json.dumps({"event": "combine", "status": "applying", "attempt": 1}) + "\n")
    files = _files(repo)
    code, launched = await _resume_stop(repo, result.flow_session)
    assert code == delegate_edit.COMBINE_RECORDED and launched == []
    assert _files(repo) == files


async def test_oversized_changed_paths_are_listed_bounded_before_the_apply(repo):
    # About 700 characters each: long, yet within macOS's 1,024-byte path limit.
    names = [f"src/api/{i:02d}-" + "n" * 230 + "/" + "m" * 230 + "/" + "o" * 230
             for i in range(50)]
    web = [f"src/web/{i:02d}-" + "/".join(["q" * 230] * 3) for i in range(50)]

    def many(paths):
        async def work(launch):
            for rel in paths:
                path = Path(launch.workspace) / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("x\n")
            return _ok(_block("notes", "many files"))
        return work

    script = Script({f"{STEP}:lead-1": _tasks(_task("api", ["src/api"]),
                                              _task("web", ["src/web"])),
                     f"{STEP}:r1-api": many(names), f"{STEP}:r1-web": many(web),
                     f"{STEP}:lead-2": _block("summary", "s" * 60_000),
                     "review": _block("review", "verdict: approve")})
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    receipt = _receipt(result)
    assert receipt["combine"]["status"] == "applied" and receipt["combine"]["paths"] == 100
    assert all(len(p) > 690 for p in names + web)
    patch = next(o for o in receipt["outputs"] if o["type"] == "patch")
    assert patch["workspace_version"] == receipt["workspace_version_after"]
    text = (engine.flow_dir(SessionStore(), result.flow_session) / patch["path"]).read_text()
    assert len(text) < 45_000
    lines = text.splitlines()
    api = next(line for line in lines if line.startswith("- task api "))
    assert api.endswith(" more") and len(api) <= delegate_edit.LISTED_CHARS_PER_TASK + 200
    assert "(the summary was cut here)" in text


def test_the_patch_listing_is_bounded_in_names_and_characters():
    run = delegate_edit._EditDelegate.__new__(delegate_edit._EditDelegate)
    run.workers, run.step, run.summary_ref = [], {"id": STEP}, None
    tasks = tuple((f"t{i}", tuple(f"d/{i}/{n:04d}-" + "z" * 300 for n in range(500)))
                  for i in range(8))
    combination = combine.Combination("a", "b", b"", tuple(p for _, ps in tasks for p in ps),
                                      tasks)
    text = run.patch_text(combination)
    assert len(text) <= delegate_edit.LISTED_CHARS + 2_000
    for line in text.splitlines()[1:]:
        assert line.endswith(" more"), line[-40:]
        assert line.count('"d/') <= delegate_edit.LISTED_PATHS
    few = combine.Combination("a", "b", b"", ("x",), (("t", ("x",)),))
    assert text != run.patch_text(few) and run.patch_text(few).endswith('"x"')


async def test_a_patch_output_that_cannot_be_stored_applies_nothing_and_resume_applies_once(
        repo, monkeypatch):
    real = delegate_edit.art.store

    def refuse_patch(*args, **kw):
        if kw.get("type") == "patch":
            raise delegate_edit.art.ArtifactError("flow.artifact_too_large", "too large")
        return real(*args, **kw)

    monkeypatch.setattr(delegate_edit.art, "store", refuse_patch)
    files = _files(repo)
    script = Script({f"{STEP}:lead-1": _tasks(*THREE), **_appending_workers(),
                     f"{STEP}:lead-2": _block("summary", "done")})
    result = await _runner(repo, script, _config(review=False)).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == "flow.artifact_too_large"
    assert _files(repo) == files
    receipt = _receipt(result)
    assert receipt["combine"]["status"] == "refused"
    assert not any(r["event"] == "combine" and r["status"] == "applying"
                   for r in _progress(result, receipt))
    # The resume reuses every worker and the lead, and applies their work once.
    monkeypatch.setattr(delegate_edit.art, "store", real)
    again = Script({})
    resumed = await _runner(repo, again, _config(review=False),
                            flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert again.ids() == []
    assert all(_files(repo)[rel] == text for rel, text in APPENDED.items())


# --- what a lead may write -------------------------------------------------------------------


@pytest.mark.parametrize("bad, why", [
    (json.dumps([_task("a", ["src"]), _task("b", ["src/api"])]), "overlaps"),
    (json.dumps([_task("a", ["src/../etc"])]), "with an empty, . or .. part"),
    (json.dumps([_task("a", ["/etc"])]), "give a relative path"),
    (json.dumps([_task("a", [".git/hooks"])]), "inside .git"),
    (json.dumps([_task(x, [x]) for x in "abcd"]), "at most 3 may run"),
    (json.dumps([{**_task("a", ["a"]), "sources": "x"}]), "exactly the keys"),
    ("[{not json", "not valid JSON"),
])
async def test_an_invalid_task_list_stops_after_one_repair_and_runs_no_worker(repo, bad, why):
    script = Script({f"{STEP}:lead-1": _block("tasks", bad),
                     f"{STEP}:lead-1-repair": _block("tasks", bad)})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.tasks_invalid"
    assert why in str(result.stopped)
    assert script.ids() == [f"{STEP}:lead-1", f"{STEP}:lead-1-repair"]
    assert _receipt(result)["status"] == "stopped"


async def test_a_tasks_block_where_the_summary_is_due_stops_and_applies_nothing(repo):
    script = _script(**{f"{STEP}:lead-2": _tasks(_task("more", ["README.md"])),
                        f"{STEP}:lead-2-repair": _tasks(_task("more", ["README.md"]))})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.output_missing"
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"
    # Lead turn 1, three workers, lead turn 2 and its repair: within max_workers + 4.
    assert len(script.ids()) == 6 <= 3 + 4
    assert not any(i.startswith(f"{STEP}:r2-") for i in script.ids())


async def test_a_lead_repaired_on_both_turns_runs_at_most_max_workers_plus_four_sessions(repo):
    script = _script(**{f"{STEP}:lead-1": "no block at all",
                        f"{STEP}:lead-1-repair": _tasks(*THREE),
                        f"{STEP}:lead-2": _block("summary", "x") + _block("tasks", "[]"),
                        f"{STEP}:lead-2-repair": _block("summary", "done")})
    result = await _runner(repo, script, _config(review=False)).run()
    assert result.completed, result.stopped
    assert len(script.ids()) == 3 + 4
    assert _receipt(result)["final"]["repaired"] is True


async def test_a_reply_garuda_cannot_handle_still_settles_the_attempt(repo, monkeypatch):
    def broken(self, label, task):
        raise ValueError("unexpected")

    monkeypatch.setattr(delegate_edit._EditDelegate, "_capture", broken)
    result = await _runner(repo, _script()).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == delegate_edit.WORKERS_FAILED
    assert _receipt(result)["status"] == "stopped"


# --- capacity ---------------------------------------------------------------------------------


async def test_workers_run_at_most_max_parallel_at_once(repo):
    running, peak = 0, 0
    two = asyncio.Event()

    def counted(*changes):
        inner = _work(*changes)

        async def work(launch):
            nonlocal running, peak
            running += 1
            peak = max(peak, running)
            if running == 2:
                two.set()
            await two.wait()
            await asyncio.sleep(0)
            running -= 1
            return await inner(launch)
        return work

    script = _script(**{f"{STEP}:r1-api": counted(("src/api/a.py", "a = 2\n")),
                        f"{STEP}:r1-web": counted(("src/web/b.py", "b = 2\n")),
                        f"{STEP}:r1-docs": counted(("docs/guide.md", "g\n"))})
    result = await asyncio.wait_for(_runner(repo, script, _config(max_parallel=2)).run(), 60)
    assert result.completed, result.stopped
    assert peak == 2


# --- the setting, checked flows and the dashboard ----------------------------------------------


@pytest.mark.parametrize("enabled", [None, False])
def test_the_mode_is_refused_at_load_while_the_setting_is_off(enabled):
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(_config(enabled=enabled)), None)
    assert refused.value.code == "config.parallel_edits_disabled"
    assert refused.value.path == "flows.split.steps[0].delegate.mode"


def test_a_project_may_turn_parallel_edits_off_but_never_on():
    project = gy.parse({"version": 1, "approvals": {"parallel_edits": True}})
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.resolve(gy.parse(_config(enabled=None)), project)
    assert refused.value.code == "config.project_widening"
    off = gy.parse({"version": 1, "approvals": {"parallel_edits": False}})
    with pytest.raises(gy.GarudaConfigError) as disabled:
        gy.resolve(gy.parse(_config()), off)
    assert disabled.value.code == "config.parallel_edits_disabled"
    assert gy.parallel_edits_enabled(gy.resolve(gy.parse(_config()), project).config)


async def test_the_engine_refuses_the_mode_while_the_setting_is_off_before_anything(repo):
    resolved = gy.resolve(gy.parse(_config()), None)
    resolved.config["approvals"] = {}
    script = _script()
    runner = FlowRunner(SessionStore(), repo, "split", resolved.config["flows"]["split"],
                        resolved, task="go", launcher=script)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == delegate_edit.DISABLED_STOP
    assert script.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


async def test_a_checked_or_dashboard_owned_flow_refuses_the_mode(repo):
    script = _script()
    runner = _runner(repo, script)
    runner.require_owned = True
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == "flow.delegate_verification_unavailable"
    assert script.launches == []


def test_the_dashboard_cannot_start_it_and_the_pipeline_shows_the_roles_as_configured():
    from types import SimpleNamespace

    from garuda.scenarios import authority, pipeline
    from garuda.scenarios.compile import _limits

    config = _config()
    flow = gy.parse(config)["flows"]["split"]
    # Two lead turns with a repair each, and one round of workers.
    assert _limits({"steps": flow["steps"][:1]})["max_role_invocations"] == 3 + 4
    plan = SimpleNamespace(kind="flow", target="split", checks=(), workspace="/w",
                           provenance={})
    context = SimpleNamespace(kind="flow", flow=flow, role_plans={})
    envelope = authority.flow_authority(plan, context, max_permission="smart",
                                        server_epoch="e", backend_available=True,
                                        approval_available=True)
    assert not envelope["can_start"]
    assert "flow.delegate_verification_unavailable" in [b["code"]
                                                        for b in envelope["diagnostics"]]
    projected = pipeline.project_static("split", flow, gy.USER,
                                        gy.resolve(gy.parse(config), None))
    lead, worker = projected["steps"][0]["members"]
    assert lead["delegate"]["mode"] == "edit" and worker["delegate"]["approved_kinds"] == []


@pytest.mark.parametrize("key, role, words", [
    ("lead", {"harness": "native", "model_id": "m/1"}, "native loop"),
    ("worker", {"harness": "native", "model_id": "m/1"}, "native loop"),
    ("worker", {"harness": "codex", "permissions": "readonly"}, "is read-only"),
    ("lead", {"harness": "claude", "write_policy": "no-edits"}, "is read-only"),
])
async def test_a_native_or_read_only_role_is_refused_before_any_session(repo, key, role, words):
    script = _script()
    result = await _runner(repo, script, _config(**{key: role})).run()
    assert result.stopped.code == "flow.delegate_role_unsupported"
    assert words in str(result.stopped)
    assert script.launches == []


async def test_a_workspace_that_is_not_git_is_refused_before_the_intent(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "x.txt").write_text("x\n")
    script = _script()
    result = await _runner(folder, script).run()
    assert result.stopped.code == delegate_edit.WORKSPACE_STOP
    assert script.launches == []
    assert [e["event"] for e in engine.journal(SessionStore(), result.flow_session)] == []


# --- definitions and digests -------------------------------------------------------------------


def test_the_mode_is_stored_only_when_written():
    research = {"id": "r", "delegate": {"lead": "lead", "worker": "coder"}}
    parsed = gy.parse({"version": 1, "roles": {"lead": {"harness": "claude"},
                                               "coder": {"harness": "claude"}},
                       "flows": {"r": {"steps": [research]}}})
    assert "mode" not in parsed["flows"]["r"]["steps"][0]["delegate"]
    edit = gy.parse(_config())["flows"]["split"]["steps"][0]
    assert edit["delegate"] == {"mode": "edit", "lead": "lead", "worker": "coder",
                                "max_workers": 3, "max_rounds": 1}
    assert edit["outputs"] == ["notes", "patch"]
    default = gy.parse({**_config(), "flows": {"split": {"steps": [
        {"id": "b", "delegate": {"mode": "edit", "lead": "lead", "worker": "coder"}}]}}})
    assert default["flows"]["split"]["steps"][0]["delegate"]["max_workers"] == 3


@pytest.mark.parametrize("change, path", [
    ({"delegate": {"mode": "research"}}, "delegate.mode"),
    ({"delegate": {"max_rounds": 2}}, "delegate.max_rounds"),
    ({"delegate": {"max_rounds": True}}, "delegate.max_rounds"),
    ({"delegate": {"max_rounds": 1.0}}, "delegate.max_rounds"),
    ({"delegate": {"max_workers": 9}}, "delegate.max_workers"),
    ({"delegate": {"max_workers": 0}}, "delegate.max_workers"),
    ({"delegate": {"citer": "lead"}}, "delegate.citer"),
    ({"outputs": ["notes"]}, "outputs"),
    ({"outputs": ["patch", "summary"]}, "outputs"),
    ({"retries": 1}, "retries"),
    ({"long_run": {"max_hours": 1}}, "long_run"),
    ({"write_policy": "edits"}, "write_policy"),
    ({"on_result": {"pass": "review"}}, "on_result"),
])
def test_the_mode_refuses_what_it_does_not_support(change, path):
    config = _config()
    step = config["flows"]["split"]["steps"][0]
    for key, value in change.items():
        if key == "delegate":
            step["delegate"] = {**step["delegate"], **value}
        else:
            step[key] = value
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(config)
    assert refused.value.code == "config.invalid"
    assert refused.value.path == f"flows.split.steps[0].{path}"


# --- a hostile worker repository ---------------------------------------------------------------


@pytest.fixture
def base(repo, tmp_path):
    return combine.capture_base(repo, tmp_path / "flow" / "base")


def _worker(base, tmp_path, name="w"):
    return combine.worker_repository(base, tmp_path / "flow" / name)


def _index(worker: Path, path: str) -> None:
    """Write the worker's .git/index by hand: one entry at ``path`` (index version 2)."""
    oid = bytes.fromhex(snap.git(worker, "hash-object", "-w", "--stdin",
                                 input=b"x").stdout.decode().strip())
    name = path.encode()
    entry = struct.pack(">10I", 0, 0, 0, 0, 0, 0, 0o100644, 0, 0, 1) + oid
    entry += struct.pack(">H", len(name)) + name
    entry += b"\0" * (8 - (62 + len(name)) % 8)
    body = b"DIRC" + struct.pack(">II", 2, 1) + entry
    (worker / ".git" / "index").write_bytes(body + hashlib.sha1(body).digest())


@pytest.mark.parametrize("entry", ["../secret.txt", "{secret}", ".git/config", ".git",
                                   "src/../../secret.txt", "src//a.py"])
def test_an_index_naming_a_path_outside_the_copy_is_refused_before_any_read(
        base, tmp_path, monkeypatch, entry):
    secret = tmp_path / "flow" / "secret.txt"
    secret.write_text("not the worker's\n")
    worker = _worker(base, tmp_path)
    _index(worker, entry.format(secret=secret))
    read = []
    real = snap._read_no_follow
    monkeypatch.setattr(snap, "_read_no_follow",
                        lambda path, mode: read.append(str(path)) or real(path, mode))
    with pytest.raises(combine.CombineRefused) as refused:
        combine.capture_worker(worker, base, task="w")
    assert refused.value.code == combine.WORKER_UNREADABLE
    assert "snapshot.unsafe_path" in refused.value.message
    assert read == []


def _config_text(worker: Path, text: str) -> None:
    with open(worker / ".git" / "config", "a") as handle:
        handle.write(text)


def test_hostile_git_config_runs_nothing_and_reads_nothing_into_the_result(repo, base, tmp_path):
    """What a worker that can write files (not run commands) can put in its .git: none of
    it makes Garuda run a program, and nothing outside the copy reaches the result."""
    marker = tmp_path / "ran"
    included = tmp_path / "included"
    included.write_text(f"[core]\n\tfsmonitor = touch {marker}\n")
    attributes = tmp_path / "attributes"
    attributes.write_text("*.py filter=evil diff=evil\n")
    vectors = {
        "fsmonitor through include.path": f"[include]\n\tpath = {included}\n",
        "an alias over a builtin": f"[alias]\n\tls-files = !touch {marker}\n",
        "a filter through core.attributesFile": (
            f"[core]\n\tattributesFile = {attributes}\n[filter \"evil\"]\n\tclean = touch "
            f"{marker}\n\tsmudge = touch {marker}\n[diff \"evil\"]\n\ttextconv = touch {marker}\n"),
        "pager and ssh": (f"[core]\n\tpager = touch {marker}\n\tsshCommand = touch {marker}\n"
                          f"[pager]\n\tls-files = touch {marker}\n"),
        "excludesFile on a device": "[core]\n\texcludesFile = /dev/zero\n",
        "attributesFile on a device": "[core]\n\tattributesFile = /dev/zero\n",
        "hooks": "",
    }
    for name, text in vectors.items():
        worker = _worker(base, tmp_path, name.replace(" ", "-"))
        _config_text(worker, text)
        hooks = worker / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for hook in ("post-index-change", "fsmonitor-watchman", "reference-transaction"):
            (hooks / hook).write_text(f"#!/bin/sh\ntouch {marker}\n")
            (hooks / hook).chmod(0o755)
        (worker / "src/api/a.py").write_text("a = 5\n")
        result = combine.capture_worker(worker, base, task="w")
        assert result.paths == ("src/api/a.py",), name
        assert not marker.exists(), name


@pytest.mark.parametrize("text", [
    "[core]\n\tworktree = {repo}\n",
    "[include]\n\tpath = /dev/zero\n",
    "[core]\n\trepositoryformatversion = 1\n[extensions]\n\tunknown = 1\n",
])
def test_config_that_points_elsewhere_is_a_typed_refusal(repo, base, tmp_path, text):
    worker = _worker(base, tmp_path)
    _config_text(worker, text.format(repo=repo))
    with pytest.raises(combine.CombineRefused) as refused:
        combine.capture_worker(worker, base, task="w")
    assert refused.value.code == combine.WORKER_UNREADABLE


@pytest.mark.parametrize("secret_text", ["TOKEN=abc\n", "[user]\n\tname = TOKEN-abc\n",
                                         "not a config file: TOKEN abc\n"])
def test_an_included_file_outside_the_copy_never_reaches_the_result(base, tmp_path,
                                                                    secret_text):
    secret = tmp_path / "secret.txt"
    secret.write_text(secret_text)
    worker = _worker(base, tmp_path)
    _config_text(worker, f"[include]\n\tpath = {secret}\n")
    try:
        result = combine.capture_worker(worker, base, task="w")
    except combine.CombineRefused as exc:
        assert exc.code == combine.WORKER_UNREADABLE and "TOKEN" not in str(exc)
        return
    assert result.paths == () and b"TOKEN" not in result.patch


@pytest.mark.parametrize("name, write", [
    ("commondir", lambda w, repo: (w / ".git" / "commondir").write_text(f"{repo}/.git\n")),
    ("alternates", lambda w, repo: (w / ".git" / "objects" / "info" / "alternates").write_text(
        f"{repo}/.git/objects\n")),
])
def test_metadata_pointing_at_the_real_repository_brings_none_of_it_in(repo, base, tmp_path,
                                                                       name, write):
    (repo / "only-in-real.txt").write_text("real\n")
    worker = _worker(base, tmp_path)
    write(worker, repo)
    try:
        result = combine.capture_worker(worker, base, task="w")
    except combine.CombineRefused as exc:
        assert exc.code == combine.WORKER_UNREADABLE
        return
    assert result.paths == () and result.tree == base.tree


async def test_a_worker_that_crafts_its_index_fails_and_nothing_is_applied(repo, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("secret\n")

    async def crafty(launch):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        _index(Path(launch.workspace), "../../../../secret.txt")
        return _ok(_block("notes", "done"))

    result = await _runner(repo, _script(**{f"{STEP}:r1-web": crafty})).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["refusal"]["code"] == combine.WORKER_UNREADABLE
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"


# --- workers interfering with each other and with Garuda's records ------------------------------


def _base_of(launch) -> Path:
    return engine.flow_dir(SessionStore(), launch.flow_session) / "delegate" / f"{STEP}-1" / "base"


async def test_a_worker_writing_beside_its_copy_reaches_no_other_copy_or_record(repo):
    web_started, wrote = asyncio.Event(), asyncio.Event()

    async def neighbour(launch):
        await asyncio.wait_for(web_started.wait(), 30)  # the web copy exists by now
        root = Path(launch.workspace)
        (root / "src/api/a.py").write_text("a = 2\n")
        # Where a sibling copy, the stored patches and the base used to be.
        for rel in ("../r1-web/src/web/b.py", "../patches/r1-web.patch",
                    "../base/src/web/b.py"):
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("hijacked\n")
        wrote.set()
        return _ok(_block("notes", "api done"))

    async def web(launch):
        web_started.set()
        await asyncio.wait_for(wrote.wait(), 30)
        target = Path(launch.workspace) / "src/web/b.py"
        assert target.read_text() == "b = 1\n"
        target.write_text("b = 2\n")
        return _ok(_block("notes", "web done"))

    result = await _runner(repo, _script(**{f"{STEP}:r1-api": neighbour,
                                            f"{STEP}:r1-web": web})).run()
    assert result.completed, result.stopped
    assert (repo / "src/web/b.py").read_text() == "b = 2\n"
    assert (repo / "src/api/a.py").read_text() == "a = 2\n"


async def test_any_error_while_copying_the_workspace_is_a_typed_stop(repo, monkeypatch):
    def broken(destination, base_repo, **kw):
        Path(base_repo).mkdir(parents=True)
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    monkeypatch.setattr(combine, "capture_base", broken)
    script = _script()
    result = await _runner(repo, script).run()
    assert result.stopped.code == delegate_edit.WORKSPACE_STOP
    assert "UnicodeDecodeError" in str(result.stopped)
    assert script.launches == []
    assert not _attempt_dir(result.flow_session).exists()


def _tamper_config(base: Path) -> None:
    with open(base / ".git" / "config", "a") as handle:
        handle.write("[core]\n\tabbrev = 12\n")


def _tamper_ref(base: Path) -> None:
    head = snap.git(base, "rev-parse", "refs/garuda/snapshot").stdout.decode().strip()
    tree = snap.git(base, "rev-parse", f"{head}^{{tree}}").stdout.decode().strip()
    other = snap.git(base, "commit-tree", tree, "-m", "other").stdout.decode().strip()
    snap.git(base, "update-ref", "refs/garuda/snapshot", other)


def _tamper_replace(base: Path) -> None:
    head = snap.git(base, "rev-parse", "refs/garuda/snapshot").stdout.decode().strip()
    tree = snap.git(base, "rev-parse", f"{head}^{{tree}}").stdout.decode().strip()
    other = snap.git(base, "commit-tree", tree, "-m", "other").stdout.decode().strip()
    snap.git(base, "update-ref", f"refs/replace/{head}", other)


def _tamper_alternates(base: Path) -> None:
    (base / ".git" / "objects" / "info" / "alternates").write_text("/nonexistent/objects\n")


def _tamper_object(base: Path) -> None:
    import zlib

    blob = snap.git(base, "rev-parse", "refs/garuda/snapshot:src/api/a.py").stdout.decode().strip()
    path = base / ".git" / "objects" / blob[:2] / blob[2:]
    if not path.exists():
        pytest.skip("the blob is packed here")
    path.chmod(0o644)
    path.write_bytes(zlib.compress(b"blob 6\0a = 9\n"))


TAMPERS = {"config": _tamper_config, "snapshot ref": _tamper_ref,
           "replace ref": _tamper_replace, "alternates": _tamper_alternates}


@pytest.mark.parametrize("how", sorted(TAMPERS))
def test_a_tampered_base_repository_is_refused(base, how):
    combine.verify_base(base, objects=True)
    TAMPERS[how](Path(base.repo))
    with pytest.raises(combine.CombineRefused) as refused:
        combine.verify_base(base)
    assert refused.value.code == combine.BASE_TAMPERED


def test_a_corrupted_base_object_is_refused_by_the_full_check(base):
    combine.verify_base(base)
    _tamper_object(Path(base.repo))
    combine.verify_base(base)  # the quick check reads no object
    with pytest.raises(combine.CombineRefused) as refused:
        combine.verify_base(base, objects=True)
    assert refused.value.code == combine.BASE_TAMPERED


@pytest.mark.parametrize("how", sorted(TAMPERS))
async def test_a_worker_that_tampers_with_the_base_applies_nothing(repo, how):
    async def tamper(launch):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        TAMPERS[how](_base_of(launch))
        return _ok(_block("notes", "done"))

    files = _files(repo)
    result = await _runner(repo, _script(**{f"{STEP}:r1-web": tamper})).run()
    assert result.stopped.code == "flow.step_failed"
    receipt = _receipt(result)
    assert combine.BASE_TAMPERED in json.dumps(receipt["stop"]) + json.dumps(receipt["combine"])
    assert receipt["combine"]["status"] in ("not_applied", "refused")
    assert _files(repo) == files


async def test_a_lead_that_tampers_with_the_base_before_the_combine_applies_nothing(repo):
    async def lead(launch):
        _tamper_ref(_base_of(launch))
        return _ok(_block("summary", "done"))

    files = _files(repo)
    result = await _runner(repo, _script(**{f"{STEP}:lead-2": lead})).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == combine.BASE_TAMPERED
    assert _receipt(result)["combine"]["status"] == "refused"
    assert _files(repo) == files


# --- what is left behind ------------------------------------------------------------------------


async def test_a_launcher_error_removes_every_copy_and_the_base(repo):
    async def broken(launch):
        raise RuntimeError("the launcher broke")

    runner = _runner(repo, _script(**{f"{STEP}:r1-web": broken}))
    with pytest.raises(RuntimeError):
        await runner.run()
    root = _attempt_dir(runner.flow_session)
    assert not (root / "base").exists()
    assert not _copies(runner.flow_session).exists()
    assert {p.name for p in root.iterdir()} <= {"patches"}


# --- approvals ----------------------------------------------------------------------------------


async def test_a_workers_approval_request_is_denied_whoever_runs_the_flow(repo, monkeypatch):
    from types import SimpleNamespace

    from garuda.flows import launch as launch_mod
    from garuda.interfaces import run_guard, runtime_cli

    asked = []

    async def person(action):
        asked.append(action)
        return True

    # The edit-mode sessions pass no approval handler, even when the flow has one.
    script = _script()
    result = await _runner(repo, script, approval_handler=person).run()
    assert result.completed, result.stopped
    assert all(launch.approval_handler is None for launch in script.launches
               if launch.step_id.startswith(f"{STEP}:"))
    # And the ACP launch answers a worker's asks with nobody: denied (and audited by
    # the broker), in a terminal run and an unattended one alike.
    seen = []

    async def fake_run_acp_task(prompt, **kw):
        seen.append(kw)
        return {"session_id": kw["session_id"], "status": "completed",
                "reply": _block("notes", "n")}

    monkeypatch.setattr(runtime_cli, "run_acp_task", fake_run_acp_task)
    runner = _runner(repo, Script({}), approval_handler=person)
    plan = runner._role_plan("coder", step=STEP)
    for handler in (person, None):
        await launch_mod._acp(engine.StepLaunch(
            flow_session=runner.flow_session, step_id=f"{STEP}:r1-api", role="coder",
            role_plan=plan, prompt="p", workspace=str(repo), capability=None, attempt=1,
            no_edits=False, store=SessionStore(), approval_handler=handler))
    for kw in seen:
        assert kw["approval"] is None and not kw.get("external_approvals")
        answer = run_guard.approval_answerer(kw["approval"])
        assert await answer(SimpleNamespace(action="edit src/api/a.py")) is False
    assert asked == []


# --- stored patches -----------------------------------------------------------------------------


def test_a_stored_patch_is_restored_only_when_it_proves_against_the_base(repo, base, tmp_path):
    worker = _worker(base, tmp_path)
    (worker / "src/api/a.py").write_text("a = 7\n")
    result = combine.capture_worker(worker, base, task="api")
    restored = combine.restore_worker(base, result.patch, tree=result.tree,
                                      paths=list(result.paths), task="api")
    assert (restored.tree, restored.paths, restored.patch) == (result.tree, result.paths,
                                                               result.patch)
    # A patch whose digest the record matches but made against another base.
    (repo / "src/api/a.py").write_text("a = 3\n")
    other_base = combine.capture_base(repo, tmp_path / "flow" / "other-base")
    other = _worker(other_base, tmp_path, "w2")
    (other / "src/api/a.py").write_text("a = 8\n")
    foreign = combine.capture_worker(other, other_base, task="api")
    for patch, tree, paths in ((foreign.patch, foreign.tree, list(foreign.paths)),
                               (result.patch, foreign.tree, list(result.paths)),
                               (result.patch, result.tree, ["src/api/a.py", "README.md"]),
                               (b"not a patch", result.tree, list(result.paths))):
        with pytest.raises(combine.CombineRefused) as refused:
            combine.restore_worker(base, patch, tree=tree, paths=paths, task="api")
        assert refused.value.code == combine.WORKER_UNREADABLE


async def test_a_foreign_patch_with_a_matching_digest_is_not_reused(repo, tmp_path):
    script = _script(**{f"{STEP}:r1-web": _work(notes=False)})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    # Replace api's stored patch with one made against another base, and its record's
    # digest with the new file's: the digest matches, the proof does not.
    other_repo = tmp_path / "other"
    _git(tmp_path, "clone", "-q", str(repo), str(other_repo))
    (other_repo / "src/api/a.py").write_text("something else\n")
    other_base = combine.capture_base(other_repo, tmp_path / "ob")
    other = combine.worker_repository(other_base, tmp_path / "ow")
    (other / "src/api/a.py").write_text("a = 2\n")
    foreign = combine.capture_worker(other, other_base, task="api")
    progress = engine.flow_dir(SessionStore(), result.flow_session) / "progress" / \
        f"{STEP}-1{delegate.PROGRESS_SUFFIX}"
    rows = [json.loads(line) for line in progress.read_text().splitlines()]
    for row in rows:
        if row.get("event") == "worker" and row.get("task") == "api":
            stored = engine.flow_dir(SessionStore(), result.flow_session) / row["patch"]["file"]
            stored.chmod(0o600)
            stored.write_bytes(foreign.patch)
            row["patch"]["digest"] = foreign.patch_digest
    progress.write_text("".join(json.dumps(row) + "\n" for row in rows))
    again = Script({**_workers(), f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", "verdict: approve")})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    assert f"{STEP}:r1-api" in again.ids() and f"{STEP}:r1-docs" not in again.ids()
    assert (repo / "src/api/a.py").read_text() == "a = 2\n"


# --- names Git lists ------------------------------------------------------------------------------


NAMES = ["new\nline.txt", "tab\there.txt", 'quo"te.txt', "...", "x..y", "-dash",
         "ünïcödé.txt", "a/.git-keep", "notes/.GIT/f", ".gitx", "dir/./skip"]


@pytest.mark.parametrize("tracked", [False, True])
def test_every_name_git_lists_is_captured_as_before(tmp_path, tracked):
    path = tmp_path / "names"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    created = []
    for rel in NAMES:
        if rel == "dir/./skip":
            continue
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel + "\n")
        created.append(rel)
    if tracked:
        for rel in created:  # Git itself refuses to track some (notes/.GIT/f): untracked
            snap.git(path, "add", "--", rel, check=False)
        _git(path, "-c", "maintenance.auto=false", "commit", "-qm", "names")
        assert snap.git(path, "ls-files").stdout
    shot = snap.capture(path)
    listed = snap.git(path, "ls-files", "-z", "--cached", "--others",
                      "--exclude-standard").stdout.decode().split("\0")
    # Everything Git lists is captured; on a case-insensitive disk Git itself skips
    # notes/.GIT as a Git directory.
    assert sorted(e.path for e in shot.entries) == sorted(p for p in set(listed) if p)
    assert set(created) - {"notes/.GIT/f"} <= {e.path for e in shot.entries}
    if not (path / ".GIT").exists():  # a case-sensitive disk
        assert "notes/.GIT/f" in {e.path for e in shot.entries}


def test_a_nested_repository_stays_an_unsupported_type(tmp_path):
    path = tmp_path / "outer"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n")
    (path / "vendor").mkdir()
    _git(path / "vendor", "init", "-q")
    (path / "vendor" / "v.txt").write_text("v\n")
    with pytest.raises(snap.SnapshotRefused) as refused:
        snap.capture(path)
    assert refused.value.code == "snapshot.unsupported_type"


@pytest.mark.parametrize("entry, safe", [
    ("../x", False), ("/etc/x", False), ("a/../../x", False), ("a//b", False),
    (".git", False), (".git/config", False), ("vendor/", True), (".", True),
    ("a/./b", True), ("notes/.GIT/f", True), ("a/.git/config", True), (".gitx", True),
    ("x..y", True), ("...", True),
])
def test_the_unsafe_path_rule(tmp_path, entry, safe):
    (tmp_path / ".git").mkdir()
    assert snap._unsafe(tmp_path, entry) is (not safe)


def test_a_top_level_git_in_another_case_is_unsafe_only_when_it_is_the_git_directory(tmp_path):
    (tmp_path / ".git").mkdir()
    if (tmp_path / ".GIT").exists():  # a case-insensitive disk: it is the Git directory
        assert snap._unsafe(tmp_path, ".GIT/config") is True
    else:
        (tmp_path / ".GIT").mkdir()
        assert snap._unsafe(tmp_path, ".GIT/config") is False  # another directory here
        other = tmp_path / "ci"
        other.mkdir()
        (other / ".git").mkdir()
        (other / ".Git").symlink_to(other / ".git")  # what a case-insensitive disk gives
        assert snap._unsafe(other, ".Git/config") is True


def test_garudas_git_reads_the_objects_themselves_not_a_replace_ref(tmp_path):
    path = tmp_path / "r"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("one\n")
    _git(path, "add", "-A")
    _git(path, "commit", "-qm", "one")
    one = _git_out(path, "rev-parse", "HEAD").strip()
    tree = _git_out(path, "rev-parse", "HEAD^{tree}").strip()
    (path / "a.txt").write_text("two\n")
    _git(path, "commit", "-qam", "two")
    two = _git_out(path, "rev-parse", "HEAD").strip()
    _git(path, "replace", one, two)
    plain = subprocess.run(["git", "-C", str(path), "rev-parse", f"{one}^{{tree}}"],
                           capture_output=True, text=True).stdout.strip()
    assert plain != tree  # Git itself follows the replace ref
    assert _git_out(path, "rev-parse", f"{one}^{{tree}}").strip() == tree


async def test_a_file_name_that_is_not_utf8_is_a_typed_refusal_with_nothing_left(repo):
    try:
        fd = os.open(bytes(repo) + b"/bad\xff.txt", os.O_WRONLY | os.O_CREAT, 0o644)
    except OSError as exc:
        pytest.skip(f"this file system refuses such names: {exc}")
    os.close(fd)
    with pytest.raises(snap.SnapshotRefused) as refused:
        snap.capture(repo)
    assert refused.value.code == "snapshot.unsupported_name"
    script = _script()
    result = await _runner(repo, script).run()
    assert result.stopped.code == delegate_edit.WORKSPACE_STOP
    assert "unsupported_name" in str(result.stopped)
    assert script.launches == []
    assert [e["event"] for e in engine.journal(SessionStore(), result.flow_session)] == []
    assert not _attempt_dir(result.flow_session).exists()


# --- workspaces ---------------------------------------------------------------------------------


async def test_uncommitted_and_untracked_files_reach_every_copy_and_stay(repo):
    (repo / "README.md").write_text("readme, edited and not committed\n")
    (repo / "todo.txt").write_text("untracked\n")
    (repo / "build").mkdir()
    (repo / "build" / "out.bin").write_text("ignored\n")
    seen = {}

    async def look(launch):
        root = Path(launch.workspace)
        seen[_label(launch)] = ((root / "README.md").read_text(), (root / "todo.txt").is_file(),
                                (root / "build").exists())
        return await _workers()[launch.step_id](launch)

    script = _script(**{f"{STEP}:r1-api": look})
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    assert seen["r1-api"] == ("readme, edited and not committed\n", True, False)
    assert (repo / "README.md").read_text() == "readme, edited and not committed\n"
    assert (repo / "todo.txt").is_file() and (repo / "build" / "out.bin").is_file()
    assert (repo / "src/api/a.py").read_text() == "a = 2\n"
    assert "| === README.md" not in script.launch("review").prompt


async def test_a_repository_with_no_commits(tmp_path):
    path = tmp_path / "fresh"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    for rel in ("src/api/a.py", "src/web/b.py", "docs/guide.md"):
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text("x\n")
    result = await _runner(path, _script()).run()
    assert result.completed, result.stopped
    assert (path / "src/api/new.py").read_text() == "n = 1\n"
    assert _git_out(path, "rev-parse", "--verify", "-q", "HEAD") == ""
    assert _git_out(path, "ls-files") == ""


def test_a_worktree_flow_combines_into_its_worktree_and_flow_show_says_so(
        repo, monkeypatch, capsys):
    from garuda.workspace.worktrees import worktrees_root
    from tests.test_runtime_cli import _main

    config = _config()
    config["flows"]["split"]["isolation"] = "worktree"
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(gy.dump(gy.parse(config)))
    before = _state(repo)
    script = _script()
    monkeypatch.setattr("garuda.flows.launch.launch_step", script)
    code, out = _main(monkeypatch, capsys, "flow", "run", "split", "-t", "ship it",
                      "--workspace", str(repo))
    assert code == 0, out
    worktree = Path(script.launch("review").workspace)
    assert worktree != repo and worktrees_root().resolve() in worktree.parents
    assert (worktree / "src/api/a.py").read_text() == "a = 2\n"
    # The checkout is untouched (the worktree flow's own branch and checkpoints aside).
    assert (repo / "src/api/a.py").read_text() == "a = 1\n"
    assert {k: v for k, v in _state(repo).items() if k != "refs"} == \
        {k: v for k, v in before.items() if k != "refs"}
    flow_id = json.loads(next(line for line in out.splitlines()
                              if line.startswith("{")))["flow_session"]
    code, out = _main(monkeypatch, capsys, "flow", "show", flow_id)
    assert code == 0, out
    assert "round 1: 3 workers, 3 done, 0 failed" in out
    assert "combined: 4 file(s) from 3 worker(s) applied to the workspace" in out
