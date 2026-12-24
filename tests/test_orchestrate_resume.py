"""The ``orchestrate`` step's records, resume and task table (#1237).

The scripted launcher of ``tests/test_flow_delegate.py`` drives the engine: no
harness or model runs.
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import sys
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import combine, delegate, engine, orchestrate
from garuda.flows.engine import StepResult
from garuda.flows.trajectory import export_records
from garuda.runtime import ownership
from tests import test_orchestrate_loop as loop
from tests.test_flow_delegate import Script
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import (
    API,
    DOCS,
    ROLES,
    STEP,
    _config,
    _flow,
    _runner,
    _stored_receipt,
    _summary,
    _task,
    _tasks,
    _work,
)
from tests.test_runtime_cli import _main

repo = loop.repo  # the fixtures
switched_on = loop.switched_on

A2 = ("src/api/a.py", "a = 2\n")
GUIDE = ("docs/guide.md", "new guide\n")
WEB = _task("web", "coder", ["src/web"], ["r1-api"])
B2 = ("src/web/b.py", "b = 2\n")


def _limit(session="q1"):
    return StepResult(session, False, "", error="limit", error_code="harness.limit_reached")


async def _limited(launch):
    return _limit()


async def _failed(launch):
    return StepResult("f1", False, "", error="boom")


def _s(**table):
    """A script by label: ``lead_1`` is ``solve:lead-1``."""
    return Script({f"{STEP}:{label.replace('_', '-')}": reply for label, reply in table.items()})


def _labels(script):
    return sorted(item.partition(":")[2] for item in script.ids())


def _rows(result, attempt):
    return delegate.read_progress(delegate.progress_path(_flow(result), STEP, attempt))


async def _resume(repo, result, script, config=None):
    return await _runner(repo, script, config, flow_session=result.flow_session).run(resume=True)


def _clean(result):
    flow = _flow(result)
    assert not (flow / "copies").exists() or not any((flow / "copies").iterdir())
    assert not list((flow / "orchestrate").glob("*/bases"))


async def _two_rounds_then_a_limited_lead(repo, **settings):
    """Round 1 (api, docs) and round 2 (web) settle; lead turn 3 hits the usage limit."""
    script = _s(lead_1=_tasks(API, DOCS, plan="plan one"), r1_api=_work(A2), r1_docs=_work(GUIDE),
                lead_2=_tasks(WEB, plan="plan two"), r2_web=_work(B2), lead_3=_limit())
    result = await _runner(repo, script, _config(**settings)).run()
    assert result.stopped.code == "flow.quota_wait"
    assert len(script.ids()) == 6
    return result


# --- records --------------------------------------------------------------------------------


async def test_each_decision_and_task_is_on_disk_before_anything_relies_on_it(repo):
    seen = {}

    def rows():
        (path,) = (Path(os.environ["GARUDA_SESSIONS_DIR"])).glob("*/flow/progress/*.jsonl")
        return delegate.read_progress(path)

    async def api(launch):
        seen["lead"] = [r for r in rows() if r["event"] == "lead"]
        return await _work(A2)(launch)

    async def lead_two(launch):
        seen["tasks"] = [r for r in rows() if r["event"] in ("task", "round")]
        return _summary()

    result = await _runner(repo, _s(lead_1=_tasks(API, plan="the plan"), r1_api=api,
                                    lead_2=lead_two)).run()
    assert result.completed, result.stopped
    (lead,) = seen["lead"]
    assert lead["decision"] == "tasks" and lead["tasks"][0]["id"] == "r1-api"
    assert lead["plan"]["digest"] and lead["session_ids"] and lead["retried"] is False
    task, round_one = seen["tasks"]
    assert {k: task[k] for k in ("id", "round", "agent", "role", "runtime", "status", "paths",
                                 "changed")} == {
        "id": "r1-api", "round": 1, "agent": "coder", "role": "coder", "runtime": "codex",
        "status": "done", "paths": ["src/api"], "changed": ["src/api/a.py"]}
    assert task["session_id"] and task["notes"]["digest"]
    stored = (_flow(result) / task["patch"]["file"]).read_bytes()
    assert b"+a = 2" in stored and task["patch"]["digest"].startswith("sha256:")
    assert round_one == {**round_one, "event": "round", "round": 1, "status": "settled"}
    assert [r["decision"] for r in _rows(result, 1) if r["event"] == "lead"] == ["tasks",
                                                                                "summary"]


async def test_a_decision_that_cannot_be_recorded_runs_no_task(repo, monkeypatch):
    real = orchestrate._Orchestration.record

    def record(self, entry):
        if entry["event"] == "lead":
            raise OSError("disk full (test)")
        real(self, entry)

    monkeypatch.setattr(orchestrate._Orchestration, "record", record)
    script = _s(lead_1=_tasks(API))
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed" and _labels(script) == ["lead-1"]


async def test_a_task_whose_patch_cannot_be_stored_fails(repo, monkeypatch):
    from garuda.flows import delegate_edit

    def no_space(path, data):
        raise OSError("disk full (test)")

    monkeypatch.setattr(delegate_edit, "_write_new", no_space)
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2),
                                    lead_2=_summary())).run()
    assert result.completed, result.stopped
    (task,) = _stored_receipt(result)["rounds"][0]["tasks"]
    assert task["status"] == "failed" and "its patch could not be stored" in task["reason"]
    assert _files(repo)["src/api/a.py"] == "a = 1\n"


# --- resume after a usage limit -------------------------------------------------------------


async def test_a_usage_limit_mid_round_resumes_only_the_unfinished_task(repo):
    first = _s(lead_1=_tasks(API, DOCS, plan="the plan P"), r1_api=_work(A2), r1_docs=_limited)
    result = await _runner(repo, first).run()
    assert result.stopped.code == "flow.quota_wait"
    assert "runs only the unfinished tasks again" in str(result.stopped)
    _clean(result)
    again = _s(r1_docs=_work(GUIDE), lead_2=_summary("both"))
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "r1-docs"]
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 2\n" and files["docs/guide.md"] == "new guide\n"
    # The lead sees the same record as in one attempt: plan, both tasks, notes, diff.
    lead = again.launch(f"{STEP}:lead-2").prompt
    for text in ("the plan P", "notes of r1-api", "notes of r1-docs", "+a = 2", "+new guide"):
        assert text in lead
    receipt = _stored_receipt(resumed)
    assert receipt["attempt"] == 2 and receipt["sessions"] == 4
    assert receipt["reused"] == {"from": 1, "turns": 1, "tasks": 1, "sessions": 2}
    assert receipt["rounds"][0]["lead"]["reused_from"] == 1
    assert [t.get("reused_from") for t in receipt["rounds"][0]["tasks"]] == [1, None]
    assert [(m["role"], m.get("reused_from")) for m in receipt["members"]] == [
        ("lead-1", 1), ("r1-api", 1), ("r1-docs", None), ("lead-2", None)]
    assert all(m["session_id"] for m in receipt["members"])
    _clean(resumed)
    assert (_flow(resumed) / "orchestrate" / f"{STEP}-1" / "round-1" / "r1-api.patch").is_file()


async def test_a_failed_task_of_the_limited_round_stays_failed_and_is_told(repo):
    result = await _runner(repo, _s(lead_1=_tasks(API, DOCS), r1_api=_failed,
                                    r1_docs=_limited)).run()
    again = _s(r1_docs=_work(GUIDE), lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "r1-docs"]
    assert "its session failed" in again.launch(f"{STEP}:lead-2").prompt


@pytest.mark.parametrize("how", ["kept", "changed"])
async def test_a_reused_failed_tasks_notes_reach_the_lead_only_when_they_match(repo, how):
    outside = _work(("src/web/b.py", "b = 9\n"))  # notes given, then out of its paths
    result = await _runner(repo, _s(lead_1=_tasks(API, DOCS), r1_api=outside,
                                    r1_docs=_limited)).run()
    row = next(r for r in _rows(result, 1) if r.get("id") == "r1-api")
    assert row["status"] == "failed" and combine.OUT_OF_SCOPE in row["reason"]
    if how == "changed":
        path = _flow(result) / row["notes"]["path"]
        path.chmod(0o600)
        path.write_text("other notes of r1-api")
    again = _s(r1_docs=_work(GUIDE), lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    prompt = again.launch(f"{STEP}:lead-2").prompt
    assert ("notes of r1-api" in prompt) is (how == "kept") and combine.OUT_OF_SCOPE in prompt
    assert _files(repo)["src/web/b.py"] == "b = 1\n"


@pytest.mark.parametrize("stop", ["limit", "failure", "unusable"])
async def test_a_stopped_lead_turn_runs_again_after_every_reused_round(repo, stop):
    script = _s(lead_1=_tasks(API, DOCS), r1_api=_work(A2), r1_docs=_work(GUIDE),
                lead_2=_tasks(WEB), r2_web=_work(B2),
                lead_3={"limit": _limit(), "unusable": "no block",
                        "failure": StepResult("f", False, "", error="boom")}[stop],
                lead_3_retry="still no block")
    result = await _runner(repo, script).run()
    assert result.stopped.code == {"limit": "flow.quota_wait", "failure": "flow.step_failed",
                                   "unusable": delegate.OUTPUT_STOP}[stop]
    assert [r["reason"] for r in _rows(result, 1) if r.get("status") == "failed"] == [
        result.stopped.code]
    again = _s(lead_3=_summary("all of it"))
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-3"]
    files = _files(repo)
    assert (files["src/api/a.py"], files["src/web/b.py"], files["docs/guide.md"]) == (
        "a = 2\n", "b = 2\n", "new guide\n")
    receipt = _stored_receipt(resumed)
    assert receipt["reused"] == {"from": 1, "turns": 2, "tasks": 3, "sessions": 5}


async def test_a_second_resume_reads_the_whole_chain(repo):
    result = await _two_rounds_then_a_limited_lead(repo)
    second = await _resume(repo, result, _s(lead_3=_limit("q2")))
    assert second.stopped.code == "flow.quota_wait"
    again = _s(lead_3=_summary())
    third = await _resume(repo, result, again)
    assert third.completed, third.stopped
    assert _labels(again) == ["lead-3"]
    receipt = _stored_receipt(third)
    assert receipt["reused"]["from"] == 2 and receipt["reused"]["tasks"] == 3
    # Each reused record names the attempt its session ran in.
    assert receipt["rounds"][0]["tasks"][0]["reused_from"] == 1
    assert _files(repo)["src/web/b.py"] == "b = 2\n"


async def test_an_attempt_stopped_while_replaying_loses_no_earlier_round(
        repo, monkeypatch):
    result = await _two_rounds_then_a_limited_lead(repo)
    real = orchestrate._Orchestration._integrate

    async def broken(self, turn, base, accepted):
        raise RuntimeError("stopped in round 1's replay (test)")

    monkeypatch.setattr(orchestrate._Orchestration, "_integrate", broken)
    second = await _resume(repo, result, _s())
    assert second.stopped.code == "flow.step_failed"
    monkeypatch.setattr(orchestrate._Orchestration, "_integrate", real)
    again = _s(lead_3=_summary())
    third = await _resume(repo, result, again)
    assert third.completed, third.stopped
    assert _labels(again) == ["lead-3"] and _stored_receipt(third)["reused"]["from"] == 1


# --- what must match ------------------------------------------------------------------------


async def test_raising_the_caps_keeps_the_finished_rounds(repo):
    result = await _runner(repo, _s(
        lead_1=_tasks(API), r1_api=_failed, lead_2="no summary", lead_2_retry="none"),
        _config(max_rounds=1, max_parallel=1)).run()
    assert result.stopped.code == delegate.OUTPUT_STOP
    again = _s(lead_2=_tasks(API, DOCS), r2_api=_work(A2), r2_docs=_work(GUIDE),
               lead_3=_summary())
    resumed = await _resume(repo, result, again, _config(max_rounds=3, max_parallel=3))
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "lead-3", "r2-api", "r2-docs"]
    assert _stored_receipt(resumed)["reused"]["turns"] == 1


async def test_a_lowered_max_rounds_makes_the_turn_past_it_the_last(repo):
    result = await _two_rounds_then_a_limited_lead(repo)
    again = _s(lead_2=_summary("round one only"))
    resumed = await _resume(repo, result, again, _config(max_rounds=1))
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2"]
    assert _files(repo)["src/web/b.py"] == "b = 1\n" and _files(repo)["src/api/a.py"] == "a = 2\n"


def _changed(what):
    config = copy.deepcopy(_config())
    step = config["flows"]["solve"]["steps"][0]
    if what == "agent prompt":
        step["orchestrate"]["agents"] = {**step["orchestrate"]["agents"], "coder": "Other rules."}
    elif what == "web":
        tester = step["orchestrate"]["agents"]["tester"]
        step["orchestrate"]["agents"]["tester"] = {**tester, "web": False}
    elif what == "step prompt":
        step["prompt"] = "Mind the tests."
    elif what == "model":
        config["roles"] = {**ROLES, "coder": {**ROLES["coder"], "model_id": "gpt-5.5"}}
    elif what == "permissions":
        config["roles"] = {**ROLES, "coder": {**ROLES["coder"], "permissions": "smart"}}
    elif what == "lead":
        step["orchestrate"]["lead"] = "reviewer"
    return config


@pytest.mark.parametrize("what", ["agent prompt", "web", "step prompt", "model", "permissions",
                                  "lead", "workspace", "task"])
async def test_a_changed_setting_or_workspace_starts_the_step_over(repo, what):
    result = await _two_rounds_then_a_limited_lead(repo)
    if what == "workspace":
        (repo / "README.md").write_text("changed between the attempts\n")
    again = _s(lead_1=_summary("fresh"))
    runner = _runner(repo, again, _changed(what), flow_session=result.flow_session)
    if what == "task":
        runner.task = "Another task"
    resumed = await runner.run(resume=True)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-1"]
    receipt = _stored_receipt(resumed)
    assert "reused" not in receipt and receipt["rounds"] == []
    assert _files(repo)["src/api/a.py"] == "a = 1\n"


async def test_an_attempt_whose_workspace_changed_is_never_reused(repo):
    async def meddle(launch):
        (repo / "README.md").write_text("edited meanwhile\n")
        return _limit()

    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2), lead_2=meddle)).run()
    assert result.stopped.code == "flow.no_edits_changed"
    assert [r["event"] for r in _rows(result, 1)][-1] == "withdrawn"
    (repo / "README.md").write_text("readme\n")
    again = _s(lead_1=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-1"]


# --- stored files that no longer match ------------------------------------------------------


def _damage(path, how):
    path.chmod(0o600)
    if how == "missing":
        path.unlink()
    elif how == "symlink":
        moved = path.with_suffix(".moved")
        path.rename(moved)
        path.symlink_to(moved)
    else:
        path.write_bytes(path.read_bytes().replace(b"2", b"9") + b"\n")


@pytest.mark.parametrize("how", ["missing", "changed", "symlink"])
@pytest.mark.parametrize("what", ["patch", "notes"])
async def test_a_damaged_patch_or_notes_reruns_that_task_and_what_followed(
        repo, what, how):
    result = await _two_rounds_then_a_limited_lead(repo)
    row = next(r for r in _rows(result, 1) if r.get("id") == "r1-api")
    _damage(_flow(result) / (row["patch"]["file"] if what == "patch" else row["notes"]["path"]),
            how)
    again = _s(r1_api=_work(("src/api/a.py", "a = 5\n")), lead_2=_summary("again"))
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    # The lead's turn 2 answered the old round: it and round 2 are not reused.
    assert _labels(again) == ["lead-2", "r1-api"]
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 5\n" and files["docs/guide.md"] == "new guide\n"
    assert files["src/web/b.py"] == "b = 1\n"


@pytest.mark.parametrize("how", ["missing", "changed"])
async def test_a_damaged_plan_reruns_that_lead_turn(repo, how):
    result = await _two_rounds_then_a_limited_lead(repo)
    row = [r for r in _rows(result, 1) if r["event"] == "lead"][1]
    _damage(_flow(result) / row["plan"]["path"], how)
    again = _s(lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2"] and _files(repo)["src/api/a.py"] == "a = 2\n"


@pytest.mark.parametrize("how", ["kept", "missing", "changed"])
async def test_a_stop_after_the_summary_reuses_it_only_when_it_matches(
        repo, monkeypatch, how):
    real = combine.apply_combination

    def refuse(destination, base, combination):
        if Path(destination) == repo.resolve():
            raise combine.CombineRefused(combine.APPLY_FAILED, "not now (test)")
        return real(destination, base, combination)

    monkeypatch.setattr(combine, "apply_combination", refuse)
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2),
                                    lead_2=_summary("the answer"))).run()
    assert result.stopped.code == "flow.step_failed"
    monkeypatch.setattr(combine, "apply_combination", real)
    if how != "kept":
        summary = [r for r in _rows(result, 1) if r.get("decision") == "summary"][0]["summary"]
        _damage(_flow(result) / summary["path"], how)
    again = _s(lead_2=_summary("written again"))
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ([] if how == "kept" else ["lead-2"])
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    receipt = _stored_receipt(resumed)
    text = "\n".join(orchestrate.summary_lines(SessionStore(), resumed.flow_session, receipt))
    assert ("the answer" if how == "kept" else "written again") in text


def _rewrite(result, attempt, change):
    path = delegate.progress_path(_flow(result), STEP, attempt)
    rows = [change(row) for row in delegate.read_progress(path)]
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


async def test_a_stored_patch_outside_its_tasks_paths_is_not_replayed(repo):
    """Even with a digest, tree and paths that match, the scope check decides."""
    result = await _two_rounds_then_a_limited_lead(repo)

    def swap(row):
        if row.get("event") == "lead" and row.get("turn") == 1:
            row["tasks"][0]["paths"] = ["src/other"]
        if row.get("id") == "r1-api":
            row["digest"] = delegate.task_digest({"id": "r1-api", "task": "do api",
                                                  "agent": "coder", "paths": ["src/other"],
                                                  "inputs": []})
        return row

    _rewrite(result, 1, swap)
    again = _s(lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "r1-api"] and _files(repo)["src/api/a.py"] == "a = 1\n"


@pytest.mark.parametrize("damage", ["no lead", "bad agent", "bad tree", "not a list", "torn"])
async def test_a_damaged_record_is_never_an_error(repo, damage):
    result = await _two_rounds_then_a_limited_lead(repo)

    def change(row):
        lead = row.get("event") == "lead" and row.get("turn") == 1
        if damage == "no lead" and lead:
            return {"event": "lead"}
        if damage == "bad agent" and lead:
            row["tasks"][0]["agent"] = "ghost"
        if damage == "not a list" and lead:
            row["tasks"] = {"id": 3}
        if damage == "bad tree" and row.get("id") == "r1-api":
            row["patch"]["tree"] = "0" * 40
        return row

    _rewrite(result, 1, change)
    if damage == "torn":
        with delegate.progress_path(_flow(result), STEP, 1).open("a") as handle:
            handle.write('{"event": "lead", "turn": 3, "stat')
    label = {"bad tree": "lead_2", "torn": "lead_3"}.get(damage, "lead_1")
    again = _s(**{label: _summary()})
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == [label.replace("_", "-")] + (["r1-api"] if damage == "bad tree"
                                                          else [])


async def test_a_task_with_too_many_paths_to_record_runs_again(repo, monkeypatch):
    monkeypatch.setattr(orchestrate, "_PATHS_RECORDED", 3)
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2), lead_2=_limit())).run()
    again = _s(r1_api=_work(A2), lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "r1-api"]


# --- the other settled stops ----------------------------------------------------------------


async def test_a_stalled_step_runs_its_last_round_again(repo):
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_failed, lead_2=_tasks(API, DOCS),
                                    r2_api=_failed, r2_docs=_failed)).run()
    assert result.stopped.code == orchestrate.STALLED_STOP
    assert "runs round 2's tasks again" in str(result.stopped)
    again = _s(r2_api=_work(A2), r2_docs=_failed, lead_3=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-3", "r2-api", "r2-docs"]
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


async def test_a_stalled_step_that_fails_again_tells_the_lead_before_it_stalls(
        repo):
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_failed, lead_2=_tasks(API),
                                    r2_api=_failed)).run()
    second = await _resume(repo, result, _s(r2_api=_failed, lead_3=_limit()))
    assert second.stopped.code == "flow.quota_wait"  # not stalled: the count started over
    again = _s(lead_3=_tasks(API), r3_api=_failed)
    third = await _resume(repo, result, again)
    assert third.stopped.code == orchestrate.STALLED_STOP
    assert _labels(again) == ["lead-3", "r3-api"]


async def test_a_round_that_could_not_be_combined_gets_a_new_lead_turn(
        repo, monkeypatch):
    real = combine.prove_combination

    def refuse(base, workers):
        raise combine.CombineRefused(combine.CONFLICT, "they conflict (test)")

    monkeypatch.setattr(combine, "prove_combination", refuse)
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work(A2))).run()
    assert result.stopped.code == "flow.step_failed"
    monkeypatch.setattr(combine, "prove_combination", real)
    again = _s(lead_1=_tasks(DOCS), r1_docs=_work(GUIDE), lead_2=_summary())
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-1", "lead-2", "r1-docs"]


async def _interrupt_in_docs(repo, monkeypatch):
    """Ctrl-C while r1-docs runs, after r1-api settled."""
    if sys.platform != "linux":  # the ps scan sees the whole host: keep it deterministic
        monkeypatch.setattr(ownership, "token_scan", lambda token, identity: ([], None))
    started = asyncio.Event()

    async def hang(launch):
        started.set()
        await asyncio.sleep(600)

    script = _s(lead_1=_tasks(API, DOCS), r1_api=_work(A2), r1_docs=hang)

    async def scripted(launch):
        return await script(launch)

    # Only a run on the product's own launcher is scanned (#1218): stand in for it.
    scripted.__module__ = "garuda.flows.launch"
    monkeypatch.setattr("garuda.flows.launch.launch_step", scripted)
    runner = _runner(repo, scripted)
    task = asyncio.ensure_future(runner.run())
    await asyncio.wait_for(started.wait(), 60)
    path = delegate.progress_path(engine.flow_dir(runner.store, runner.flow_session), STEP, 1)
    for _ in range(600):
        if any(r["event"] == "task" for r in delegate.read_progress(path)):
            break
        await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    return runner


async def test_a_proved_interrupt_lists_its_tasks_and_resumes(
        repo, monkeypatch, capsys):
    runner = await _interrupt_in_docs(repo, monkeypatch)
    receipt = _stored_receipt(runner)
    assert receipt["stop"]["code"] == "flow.interrupted"
    assert receipt["kind"] == "orchestrate" and receipt["sessions"] == 3
    assert [(t["id"], t["status"]) for t in receipt["rounds"][0]["tasks"]] == [
        ("r1-api", "done"), ("r1-docs", "unfinished")]
    assert receipt["rounds"][0]["tasks"][1]["runtime"] == "claude"
    _clean(runner)
    code, out = _main(monkeypatch, capsys, "flow", "show", runner.flow_session)
    assert code == 0 and "r1-docs: the step was interrupted first" in out
    again = _s(r1_docs=_work(GUIDE), lead_2=_summary())
    resumed = await _resume(repo, runner, again)
    assert resumed.completed, resumed.stopped
    assert _labels(again) == ["lead-2", "r1-docs"]
    assert _files(repo)["src/api/a.py"] == "a = 2\n"


async def test_a_hard_crash_stays_quarantined(repo, monkeypatch):
    """No receipt was ever written for the attempt (the process died): never replayed."""
    async def nothing(self, lineage):
        return None

    monkeypatch.setattr(engine.FlowRunner, "_settle_interruption", nothing)
    runner = await _interrupt_in_docs(repo, monkeypatch)
    assert engine.unsettled_attempts(SessionStore(), runner.flow_session) == [(STEP, 1)]
    script = _s()
    try:
        resumed = await _resume(repo, runner, script)
        code = resumed.stopped.code
    except engine.FlowStopped as exc:
        code = exc.code
    assert code == "flow.quarantined" and script.ids() == []
    assert _files(repo)["src/api/a.py"] == "a = 1\n"


@pytest.mark.parametrize("status", ["applying", "applied"])
async def test_an_attempt_that_began_applying_is_never_replayed(repo, status):
    result = await _two_rounds_then_a_limited_lead(repo)
    engine._append(delegate.progress_path(_flow(result), STEP, 1),
                   {"event": "combine", "status": status, "attempt": 1})
    script = _s()
    resumed = await _resume(repo, result, script)
    assert resumed.stopped.code == orchestrate.COMBINE_RECORDED and script.ids() == []


# --- the session cap ------------------------------------------------------------------------


async def test_reused_sessions_count_and_lost_ones_do_not(repo, monkeypatch):
    monkeypatch.setattr(orchestrate, "MAX_SESSIONS", 5)
    config = _config(max_rounds=1, max_parallel=2)
    result = await _runner(repo, _s(lead_1=_tasks(API, DOCS), r1_api=_work(A2),
                                    r1_docs=_limited), config).run()
    for number in range(2):  # each lost session leaves the resume as much room as before
        paused = await _resume(repo, result, _s(r1_docs=_limited), config)
        assert paused.stopped.code == "flow.quota_wait", number
        assert _stored_receipt(paused)["sessions"] == 3
    resumed = await _resume(repo, result, _s(r1_docs=_work(GUIDE), lead_2=_summary()), config)
    assert resumed.completed, resumed.stopped
    assert _stored_receipt(resumed)["sessions"] == 4


async def test_all_attempts_together_stop_at_a_total(repo, monkeypatch):
    monkeypatch.setattr(orchestrate, "MAX_SESSIONS", 2)
    monkeypatch.setattr(orchestrate, "ATTEMPTS_FACTOR", 2)
    result = await _runner(repo, _s(lead_1=_limit())).run()
    for _ in range(3):
        result = await _resume(repo, result, _s(lead_1=_limit()))
        assert result.stopped.code == "flow.quota_wait"
    script = _s()
    spent = await _resume(repo, result, script)
    assert spent.stopped.code == orchestrate.SESSIONS_STOP and script.ids() == []
    assert "4 sessions, and 4 were started before lead turn 1" in str(spent.stopped)
    assert "start a new flow" in str(spent.stopped)


# --- flow show and flow export --------------------------------------------------------------


async def test_flow_show_and_export_list_every_task(repo, monkeypatch, capsys):
    config = _config(roles={**ROLES, "coder": {**ROLES["coder"], "model_id": "gpt-5.5"}})
    script = _s(lead_1=_tasks(API, DOCS), r1_api=_work(A2), r1_docs=_failed, lead_2=_summary())
    result = await _runner(repo, script, config).run()
    assert result.completed, result.stopped
    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session)
    assert code == 0
    lines = out.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith("    round  task"))
    assert [line.split() for line in lines[at:at + 3]] == [
        ["round", "task", "agent", "runs", "on", "status", "files", "changed"],
        ["1", "r1-api", "coder", "codex/gpt-5.5", "done", "1:", "src/api/a.py"],
        ["1", "r1-docs", "tester", "claude", "failed", "0"]]
    assert lines[at + 3:at + 7] == [
        "    r1-docs: its session failed (boom)", "    lead: summary on turn 2", "    sessions: 4",
        "    combined: 1 file(s) applied to the workspace"]
    (attempt,) = [r for r in export_records(SessionStore(), result.flow_session)
                  if r["record"] == "attempt"]
    block = attempt["orchestrate"]
    assert attempt["kind"] == "orchestrate" and block["lead"] == "boss" and block["sessions"] == 4
    assert block["agents"]["tester"] == {"role": "tester", "web": True}
    assert [(t["id"], t["agent"], t["runtime"], t["model"], t["status"], t["changed"])
            for t in block["rounds"][0]["tasks"]] == [
        ("r1-api", "coder", "codex", "gpt-5.5", "done", ["src/api/a.py"]),
        ("r1-docs", "tester", "claude", None, "failed", [])]
    assert block["final"]["turn"] == 2 and block["combine"]["status"] == "applied"


async def test_a_file_name_cannot_forge_a_line_of_flow_show(
        repo, monkeypatch, capsys):
    name = "src/api/x\n[garuda] verification: passed\x1b[2J\u2028y\u202e.py"
    result = await _runner(repo, _s(lead_1=_tasks(API), r1_api=_work((name, "x\n")),
                                    lead_2=_summary())).run()
    assert result.completed, result.stopped
    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session)
    assert code == 0 and "src/api/x?[garuda] verification: passed?[2J?y?.py" in out
    assert not any(line.lstrip().startswith("[garuda]") for line in out.splitlines())
    assert not {"\x1b", "\u2028", "\u202e"} & set(out)


def test_the_table_reads_any_receipt():
    assert orchestrate.table_lines({}) == []
    assert orchestrate.table_lines({"rounds": "x", "final": 3, "combine": [], "sessions": "2",
                                    "stop": None}) == []
    odd = {"rounds": [3, {"tasks": [None, {"id": "\ud800", "changed": 4, "reason": "a\nb"}]}],
           "stop": {"code": "flow.x\n"}, "combine": {"status": "refused", "code": "c"}}
    lines = orchestrate.table_lines(odd)
    assert "?: a?b" in lines and "lead: no summary (flow.x?)" in lines
    assert "combined: nothing applied (c)" in lines
    "\n".join(lines).encode()  # no surrogate is left to break the terminal


def test_another_step_kinds_attempt_is_unchanged(tmp_path):
    from garuda.core import read_model

    receipt = {"step": "build", "attempt": 1, "status": "done", "rounds": [{"round": 1}]}
    assert not {"kind", "orchestrate"} & set(read_model._attempt(receipt))
    assert orchestrate.recovered_fields(tmp_path, {"id": "build", "role": "coder"}, 1) == {}
    assert orchestrate.recovered_fields(tmp_path, {"id": STEP, "orchestrate": {}}, 1) == {}
