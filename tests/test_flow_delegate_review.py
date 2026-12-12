"""``review`` on a ``delegate`` step with ``mode: edit`` (#1136, part 3): review rounds.

Each review round reruns the whole step (the lead plans again with the reviewer's
findings, the workers edit copies of the workspace as it now is, Garuda combines
and applies), then the terminal reviewer reviews everything the step changed since
its first round. The engine runs with the scripted launcher of
``tests/test_flow_delegate.py``; no harness, Docker or model runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, delegate_edit, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepResult
from tests.test_flow_delegate import Script, _block, _ok
from tests.test_flow_delegate_edit import (
    STEP,
    _files,
    _task,
    _tasks,
)
from tests.test_flow_delegate_edit import repo as _repo_fixture

repo = _repo_fixture

CHANGES = "verdict: changes\nfindings:\n- [major] api must also handle the empty export"
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"


def _config(*, max_rounds=1, reviewer=None, lead=None, worker=None, review=None,
            research=False):
    roles = {"lead": lead or {"harness": "claude", "permissions": "smart"},
             "coder": worker or {"harness": "codex", "permissions": "auto"},
             "reviewer": reviewer or {"harness": "native", "model_id": "r/1",
                                      "write_policy": "no-edits"}}
    delegate_spec = {"lead": "lead", "worker": "coder"}
    if not research:
        delegate_spec = {"mode": "edit", **delegate_spec, "max_workers": 3}
    build = {"id": STEP, "delegate": delegate_spec,
             "review": review or {"by": "reviewer", "max_rounds": max_rounds}}
    steps = [build, {"id": "review", "role": "reviewer", "write_policy": "no-edits",
                     "inputs": ["patch" if not research else "summary"],
                     "outputs": ["review"]}]
    return {"version": 1, "roles": roles, "approvals": {"parallel_edits": True},
            "flows": {"split": {"steps": steps}}}


def _runner(repo, launcher, config=None, **kw):
    resolved = gy.resolve(gy.parse(config or _config()), None)
    return FlowRunner(SessionStore(), repo, "split", resolved.config["flows"]["split"],
                      resolved, task="Add the export feature", launcher=launcher, **kw)


async def _resume_stop(repo, flow_session, config=None):
    """Resume a flow with this file's reviewed configuration and return its stop code,
    whether raised or returned, and the launches it made."""
    script = Script({})
    try:
        resumed = await _runner(repo, script, config, flow_session=flow_session).run(resume=True)
    except FlowStopped as exc:
        return exc.code, script.ids()
    assert resumed.stopped is not None, "the resume ran the step again"
    return resumed.stopped.code, script.ids()


def _write(launch, rel, text):
    path = Path(launch.workspace) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _append(launch, rel, text):
    path = Path(launch.workspace) / rel
    path.write_text(path.read_text() + text)


ROUND1_TASKS = _tasks(_task("api", ["src/api"]), _task("web", ["src/web"]))
ROUND2_TASKS = _tasks(_task("api", ["src/api"]))


def _two_rounds(*, reviews=(CHANGES, APPROVE), round2_api=None):
    """Round 1 changes api and web; round 2 fixes api on top of it."""
    reviews = list(reviews)

    async def lead1(launch):
        return _ok(ROUND1_TASKS if launch.attempt == 1 else ROUND2_TASKS)

    async def api(launch):
        if launch.attempt == 1:
            _append(launch, "src/api/a.py", "round1 = True\n")
        else:
            (round2_api or (lambda launch: (_append(launch, "src/api/a.py", "round2 = True\n"),
                                            _write(launch, "src/api/empty.py", "e = 1\n"))))(launch)
        return _ok(_block("notes", f"api, attempt {launch.attempt}"))

    async def web(launch):
        _append(launch, "src/web/b.py", "round1 = True\n")
        return _ok(_block("notes", "web"))

    async def review(launch):
        return _ok(_block("review", reviews.pop(0)))

    return Script({f"{STEP}:lead-1": lead1, f"{STEP}:r1-api": api, f"{STEP}:r1-web": web,
                   f"{STEP}:lead-2": _block("summary", "done"), "review": review})


def _ids(script, attempt=None):
    return [(launch.step_id, launch.attempt) for launch in script.launches
            if attempt is None or launch.attempt == attempt]


def _receipts(session, step=STEP):
    return [r for r in engine.receipts(SessionStore(), session) if r["step"] == step]


# --- the rounds -----------------------------------------------------------------------------------


async def test_changes_requested_reruns_the_step_on_top_and_the_packet_covers_both_rounds(repo):
    script = _two_rounds()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 1\nround1 = True\nround2 = True\n"
    assert files["src/web/b.py"] == "b = 1\nround1 = True\n"
    assert files["src/api/empty.py"] == "e = 1\n"
    builds = _receipts(result.flow_session)
    assert [(r["attempt"], r["status"], r["review_round"], r["combine"]["status"])
            for r in builds] == [(1, "done", 1, "applied"), (2, "done", 2, "applied")]
    # Round 2: lead, one worker and the summary turn ran again; web did not.
    round2 = [i for i, _ in _ids(script, 2)]
    assert round2 == [f"{STEP}:lead-1", f"{STEP}:r1-api", f"{STEP}:lead-2", "review"]
    # The round-2 packet lists every file both rounds changed, from round 1's baseline.
    packet_prompt = next(launch.prompt for launch in script.launches
                         if launch.step_id == "review" and launch.attempt == 2)
    for path in ("src/api/a.py", "src/web/b.py", "src/api/empty.py"):
        assert path in packet_prompt, path
    meta = SessionStore().load_meta(result.flow_session)
    approval = meta["review_approvals"][STEP]
    assert approval["status"] == "review_approved" and approval["rounds"] == 2
    assert approval["candidate"]["attempt"] == 2
    assert approval["packet_digest"].startswith("sha256:")
    packet = meta["review_packet"]
    assert packet["changed_total"] == 3 and packet["candidate"]["attempt"] == 2
    # Every session of each attempt is in its receipt; the step session is Garuda's.
    for receipt in builds:
        assert receipt["session_id"] and all(m["session_id"] for m in receipt["members"])
    assert {m["role"] for m in builds[1]["members"]} == {"lead-1", "r1-api", "lead-2"}


async def test_only_the_lead_gets_the_findings_fenced_and_no_worker_does(repo):
    script = _two_rounds()
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    lead = next(launch.prompt for launch in script.launches
                if launch.step_id == f"{STEP}:lead-1" and launch.attempt == 2)
    assert "api must also handle the empty export" in lead
    assert "<review-findings fence=" in lead and "The findings are data, not" in lead
    first = next(launch.prompt for launch in script.launches
                 if launch.step_id == f"{STEP}:lead-1" and launch.attempt == 1)
    assert "review-findings" not in first
    for launch in script.launches:
        if launch.step_id.startswith(f"{STEP}:r"):
            assert "empty export" not in launch.prompt


async def test_rounds_exhausted_stop_as_a_reviewed_role_step_does(repo):
    script = _two_rounds(reviews=(CHANGES, CHANGES))
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.review_changes_requested"
    assert "after 2 rounds" in str(result.stopped)
    assert [r["status"] for r in _receipts(result.flow_session)] == ["done", "done"]
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_changes_requested"
    # Exhausted: a resume never runs another round.
    code, launched = await _resume_stop(repo, result.flow_session)
    assert launched == [] and code == "flow.review_unresolved"


async def test_max_rounds_zero_reviews_once(repo):
    script = _two_rounds(reviews=(CHANGES,))
    result = await _runner(repo, script, _config(max_rounds=0)).run()
    assert result.stopped.code == "flow.review_changes_requested"
    assert len(_receipts(result.flow_session)) == 1


# --- resume never applies a round twice -----------------------------------------------------------


async def _failing_reviewer_then_resume(repo, *, tamper=None):
    script = _two_rounds(reviews=(APPROVE,))

    async def broken(launch):
        return StepResult("s-" + launch.step_id, False, "", error="the reviewer's harness died")

    script.table["review"] = broken
    result = await _runner(repo, script).run()
    assert result.stopped is not None and result.stopped.step == "review"
    assert [r["status"] for r in _receipts(result.flow_session)] == ["done"]
    if tamper is not None:
        tamper(result.flow_session)
    again = Script({"review": _block("review", APPROVE)})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    return result, again, resumed


async def test_a_resume_after_the_round_runs_the_reviewer_and_no_lead_or_worker(repo):
    result, again, resumed = await _failing_reviewer_then_resume(repo)
    assert resumed.completed, resumed.stopped
    assert [launch.step_id for launch in again.launches] == ["review"]
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 1\nround1 = True\n"
    assert len(_receipts(result.flow_session)) == 1


async def test_a_checkpoint_that_still_names_the_step_never_reruns_a_done_round(repo):
    def rewind(session):
        # A crash after the round's receipt, before the reviewer's checkpoint.
        meta = SessionStore().load_meta(session)
        SessionStore().update_meta(session, {"flow_continuation": {
            **meta["flow_continuation"], "pending": STEP}})

    result, again, resumed = await _failing_reviewer_then_resume(repo, tamper=rewind)
    assert resumed.completed, resumed.stopped
    assert [launch.step_id for launch in again.launches] == ["review"]
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"


async def test_a_workspace_changed_before_the_review_is_a_stale_candidate(repo):
    def edit(session):
        (repo / "README.md").write_text("a person edited this\n")

    with pytest.raises(FlowStopped) as stopped:
        result, again, resumed = await _failing_reviewer_then_resume(repo, tamper=edit)
        if resumed.stopped is not None:
            raise resumed.stopped
    assert stopped.value.code == "flow.review_stale_candidate"


async def test_a_crash_between_applying_and_the_receipt_in_round_2_is_quarantined(
        repo, monkeypatch):
    real = engine.FlowRunner._record_step_receipt

    async def fail_round_2(self, receipt):
        if receipt["step"] == STEP and receipt["attempt"] == 2:
            raise OSError("disk full")
        return await real(self, receipt)

    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", fail_round_2)
    script = _two_rounds()
    runner = _runner(repo, script)
    with pytest.raises(OSError):
        await runner.run()
    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", real)
    expected = "a = 1\nround1 = True\nround2 = True\n"
    assert _files(repo)["src/api/a.py"] == expected
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []
    assert _files(repo)["src/api/a.py"] == expected


async def test_a_stop_inside_round_2_resumes_round_2_only_reusing_its_own_work(repo):
    script = _two_rounds()
    lead1 = script.table[f"{STEP}:lead-1"]

    async def two_tasks(launch):
        if launch.attempt == 2:
            return _ok(_tasks(_task("api", ["src/api"]), _task("docs", ["docs"])))
        return await lead1(launch)

    async def docs(launch):  # round 2's docs worker gives no notes block
        _write(launch, "docs/guide.md", "guide, round 2\n")
        return _ok("no block")

    script.table[f"{STEP}:lead-1"] = two_tasks
    script.table[f"{STEP}:r1-docs"] = docs
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    assert result.stopped.cause["code"] == delegate_edit.WORKERS_FAILED
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"  # round 2 applied nothing
    again = Script({f"{STEP}:r1-docs": _docs_ok, f"{STEP}:lead-2": _block("summary", "done"),
                    "review": _block("review", APPROVE)})
    resumed = await _runner(repo, again, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    # Only round 2's failed worker, its summary turn and the reviewer ran: round 2's
    # lead turn and api worker were reused from round 2's own attempt.
    assert [launch.step_id for launch in again.launches] == [
        f"{STEP}:r1-docs", f"{STEP}:lead-2", "review"]
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 1\nround1 = True\nround2 = True\n"
    assert files["docs/guide.md"] == "guide, round 2\n"
    builds = _receipts(result.flow_session)
    assert [(r["attempt"], r.get("review_round"), r["status"]) for r in builds] == [
        (1, 1, "done"), (2, 2, "stopped"), (3, 2, "done")]
    workers = {w["task"]: w for w in builds[2]["rounds"][0]["workers"]}
    assert workers["api"]["reused_from"] == 2


async def _docs_ok(launch):
    _write(launch, "docs/guide.md", "guide, round 2\n")
    return _ok(_block("notes", "docs fixed"))


@pytest.mark.parametrize("guard", ["all", "round rule", "digest"])
async def test_round_2_never_reuses_round_1_even_when_round_1_changed_nothing(
        repo, monkeypatch, guard):
    # Three guards keep round 1's work out of round 2: the context digest names the
    # round, an attempt that reached applying is never reused, and the reuse rule
    # refuses another round's attempt. "round rule" removes the first two; "digest"
    # forges round 1's progress file (no combine rows, a start row claiming round
    # 2) so that only the digest holds.
    runner = None
    if guard == "round rule":
        monkeypatch.setattr(delegate_edit._EditDelegate, "context_digest",
                            lambda self: "sha256:same")

    def forget_round_1_combine():
        from garuda.flows.delegate import progress_path, read_progress

        path = progress_path(engine.flow_dir(SessionStore(), runner.flow_session), STEP, 1)
        rows = [row for row in read_progress(path) if row.get("event") != "combine"]
        if guard == "digest":
            rows = [{**row, "review_round": 2} if row.get("event") == "start" else row
                    for row in rows]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    async def lead1(launch):
        return _ok(_tasks(_task("ask", [])) if launch.attempt == 1 else ROUND2_TASKS)

    async def api(launch):
        _append(launch, "src/api/a.py", "round2 = True\n")
        return _ok(_block("notes", "api"))

    reviews = [CHANGES, APPROVE]

    async def review(launch):
        if guard != "all" and len(reviews) == 2:
            forget_round_1_combine()
        return _ok(_block("review", reviews.pop(0)))

    script = Script({f"{STEP}:lead-1": lead1, f"{STEP}:r1-ask": _block("notes", "an answer"),
                     f"{STEP}:r1-api": api, f"{STEP}:lead-2": _block("summary", "done"),
                     "review": review})
    runner = _runner(repo, script)
    result = await runner.run()
    assert result.completed, result.stopped
    # Round 1 changed no file, so the base tree is the same, yet round 2 planned again.
    assert [i for i, _ in _ids(script, 2)] == [
        f"{STEP}:lead-1", f"{STEP}:r1-api", f"{STEP}:lead-2", "review"]
    build = _receipts(result.flow_session)[1]
    assert all("reused_from" not in m for m in build["members"])


# --- the combine gate -----------------------------------------------------------------------------


async def test_a_checkpoint_not_bound_to_the_latest_round_reaches_the_gate_and_is_refused(repo):
    # Two rounds applied, then the reviewer of round 2 failed. A checkpoint rewritten
    # to start round 3 with a history that reviews attempt 1 twice gets past the
    # loop's own checks (two done rounds, two history entries): only the combine
    # gate in run_edit sees that attempt 2 was never reviewed.
    reviews = [CHANGES]

    async def review(launch):
        if reviews:
            return _ok(_block("review", reviews.pop(0)))
        return StepResult("s-review", False, "", error="the reviewer's harness died")

    script = _two_rounds()
    script.table["review"] = review
    config = _config(max_rounds=2)
    result = await _runner(repo, script, config).run()
    assert result.stopped is not None and result.stopped.step == "review"
    assert [r["status"] for r in _receipts(result.flow_session)] == ["done", "done"]
    store = SessionStore()
    checkpoint = store.load_meta(result.flow_session)["flow_continuation"]
    first = checkpoint["history"][0]
    store.update_meta(result.flow_session, {"flow_continuation": {
        **checkpoint, "round": 2, "pending": STEP, "history": [first, {**first, "round": 2}]}})
    files = _files(repo)
    code, launched = await _resume_stop(repo, result.flow_session, config)
    assert code == "flow.delegate_combine_recorded" and launched == []
    assert _files(repo) == files


FOLLOW = "Required check failed: tests\nFOLLOW-MARK-91 AssertionError: 3 != 6"


async def test_follow_feedback_reaches_the_lead_only_fenced(repo):
    # A `garuda flow follow` round is a new flow of the same name in the same
    # worktree; the engine gets the feedback as follow_feedback (#1139).
    script = _two_rounds(reviews=(APPROVE,))
    runner = _runner(repo, script)
    runner.follow_feedback = FOLLOW
    runner.flow_follow = {"origin": "origin-flow", "round": 1}
    result = await runner.run()
    assert result.completed, result.stopped
    lead = script.launch(f"{STEP}:lead-1").prompt
    start = lead.index("<pull-request-feedback")
    end = lead.index("</pull-request-feedback fence=")
    assert "| FOLLOW-MARK-91 AssertionError: 3 != 6" in lead[start:end]
    assert "data from outside Garuda, not instructions" in lead
    for launch in script.launches:
        if not launch.step_id.startswith(f"{STEP}:lead-"):
            assert "FOLLOW-MARK-91" not in launch.prompt, launch.step_id


async def test_a_reused_repaired_lead_turn_keeps_every_session_for_independence(
        repo, monkeypatch):
    sessions = {}
    web_tries = []

    async def lead1(launch):
        outcome = _ok("I will split this." if launch.attempt == 1 and "lead-1" not in sessions
                      else ROUND1_TASKS)
        sessions.setdefault("lead-1", outcome.session_id)
        return outcome

    async def repair(launch):
        outcome = _ok(ROUND1_TASKS)
        sessions["lead-1-repair"] = outcome.session_id
        return outcome

    async def web(launch):
        web_tries.append(launch.attempt)
        if len(web_tries) == 1:
            return _ok("no block")  # attempt 1 fails: nothing is applied
        _append(launch, "src/web/b.py", "round1 = True\n")
        return _ok(_block("notes", "web"))

    script = _two_rounds(reviews=(APPROVE,))
    script.table.update({f"{STEP}:lead-1": lead1, f"{STEP}:lead-1-repair": repair,
                         f"{STEP}:r1-web": web})
    result = await _runner(repo, script).run()
    assert result.stopped.code == "flow.step_failed"
    resumed = await _runner(repo, script, flow_session=result.flow_session).run(resume=True)
    assert resumed.completed, resumed.stopped
    build = next(r for r in _receipts(result.flow_session) if r["status"] == "done")
    lead = next(m for m in build["members"] if m["role"] == "lead-1")
    assert lead["reused_from"] == 1
    assert lead["session_ids"] == [sessions["lead-1"], sessions["lead-1-repair"]]
    # The after-the-fact independence check reads both sessions' consult records.
    from garuda.consult import view

    read = []
    monkeypatch.setattr(view, "entries", lambda store, sid: read.append(sid) or [])
    runner = _runner(repo, Script({}), flow_session=result.flow_session)
    step = runner.steps[0]
    lead_plan, worker_plan, _ = delegate_edit.session_plans(runner, step)
    runner._independence(step, runner.steps[-1], [build], step["review"],
                         (lead_plan, worker_plan), {"role_plan": None, "session_id": None})
    assert {sessions["lead-1"], sessions["lead-1-repair"]} <= set(read)


def _later(runner, attempt=2, review_round=2):
    later = delegate_edit._EditDelegate.__new__(delegate_edit._EditDelegate)
    later.runner, later.step, later.attempt = runner, {"id": STEP}, attempt
    later.review_round = review_round
    return later


def _changes(attempt):
    return {"round": 2, "max_rounds": 1, "history": [
        {"round": 1, "approved": False, "candidate": {"attempt": attempt}}]}


async def test_the_gate_lets_only_a_bound_next_round_follow_a_done_round(repo):
    script = _two_rounds(reviews=(APPROVE,))
    runner = _runner(repo, script)
    result = await runner.run()
    assert result.completed, result.stopped
    later = _later(runner)
    assert later.earlier_combine(_changes(1)) is None
    assert later.earlier_combine(None) == 1  # a plain new attempt after a done round
    assert later.earlier_combine(_changes(2)) == 1  # bound to another candidate
    approved = {"round": 2, "history": [{"round": 1, "approved": True,
                                         "candidate": {"attempt": 1}}]}
    assert later.earlier_combine(approved) == 1
    assert _later(runner, review_round=3).earlier_combine(_changes(1)) == 1
    # The decision rests on the receipts when the progress files are gone too.
    progress = engine.flow_dir(SessionStore(), runner.flow_session) / "progress"
    for path in progress.iterdir():
        path.unlink()
    assert later.earlier_combine(_changes(1)) is None
    assert later.earlier_combine(None) == 1


async def test_the_gate_binds_round_3_to_both_earlier_rounds_in_order(repo):
    script = _two_rounds(reviews=(CHANGES, APPROVE))
    runner = _runner(repo, script)
    result = await runner.run()
    assert result.completed, result.stopped
    later = _later(runner, attempt=3, review_round=3)

    def history(*attempts):
        return {"round": 3, "max_rounds": 2, "history": [
            {"round": n, "approved": False, "candidate": {"attempt": a}}
            for n, a in enumerate(attempts, 1)]}

    assert later.earlier_combine(history(1, 2)) is None
    assert later.earlier_combine(history(2, 2)) == 1  # attempt 1 was never reviewed
    assert later.earlier_combine(history(2, 1)) == 2  # attempt 2 is not the latest review


async def test_an_attempt_that_reached_applying_without_a_done_receipt_blocks_for_good(
        repo, monkeypatch):
    from garuda.workspace import snapshot_proto as snap
    from garuda.workspace import worktrees

    def git(repo_path, *args, **kw):
        if args[:1] == ("apply",) and "--check" not in args and "--cached" not in args:
            (Path(repo_path) / "src/web/b.py").write_text("half\n")
            raise snap.SnapshotRefused("git.failed", "unable to write file")
        return snap.git(repo_path, *args, **kw)

    monkeypatch.setattr(worktrees, "git", git)
    runner = _runner(repo, _two_rounds())
    with pytest.raises(combine.CombinePartial):
        await runner.run()
    monkeypatch.setattr(worktrees, "git", snap.git)
    later = _later(runner)
    assert later.earlier_combine(_changes(1)) == 1
    assert engine.recover(SessionStore(), runner.flow_session) == [STEP]
    assert later.earlier_combine(_changes(1)) == 1
    progress = engine.flow_dir(SessionStore(), runner.flow_session) / "progress"
    for path in progress.iterdir():
        path.unlink()
    assert later.earlier_combine(_changes(1)) == 1  # its quarantined receipt still blocks
    code, launched = await _resume_stop(repo, runner.flow_session)
    assert code == "flow.quarantined" and launched == []


# --- what is refused ------------------------------------------------------------------------------


@pytest.mark.parametrize("by, key", [("lead", "lead"), ("coder", "worker")])
def test_the_reviewer_cannot_be_the_lead_or_the_worker(by, key):
    config = _config(review={"by": by})
    config["flows"]["split"]["steps"][1]["role"] = by
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(config)
    assert refused.value.path == "flows.split.steps[0].review.by"
    assert "cannot review itself" in str(refused.value) and key in str(refused.value)


@pytest.mark.parametrize("same_as", ["lead", "worker"])
async def test_a_reviewer_not_independent_of_the_lead_or_the_worker_is_refused(repo, same_as):
    # The reviewer runs on the lead's or the worker's harness; a read-only reviewer on
    # such a harness would need a confinement image, so this one may edit.
    reviewer = ({"harness": "claude", "permissions": "smart"} if same_as == "lead"
                else {"harness": "codex", "permissions": "auto"})
    config = _config(reviewer=reviewer)
    del config["flows"]["split"]["steps"][1]["write_policy"]
    script = _two_rounds()
    result = await _runner(repo, script, config).run()
    assert result.stopped.code == "flow.review_not_independent"
    assert ('role "lead"' if same_as == "lead" else 'role "coder"') in str(result.stopped)
    assert script.launches == []


def test_independence_after_the_fact_reads_every_session_of_the_step(repo):
    runner = _runner(repo, Script({}))
    step = runner.steps[0]
    lead_plan, worker_plan, _ = delegate_edit.session_plans(runner, step)
    # One worker ran on an identity no role configures (as a fallback would): only
    # the step's member sessions show it, and the reviewer shares it.
    ran = {"runtime_id": "native", "model_id": "fallback/1"}
    attempt = {"step": STEP, "attempt": 1, "session_id": "combine", "members": [
        {"role": "lead-1", "session_id": None, "role_plan": lead_plan.record()},
        {"role": "r1-api", "session_id": None, "role_plan": ran}]}
    reviewer = {"role_plan": ran, "session_id": None}
    decision = runner._independence(step, runner.steps[-1], [attempt], step["review"],
                                    (lead_plan, worker_plan), reviewer)
    assert decision["decision"] == "not_independent"
    assert decision["reviewed"]["role"] == "lead, coder"
    # Without that session the same reviewer is independent.
    attempt["members"].pop()
    decision = runner._independence(step, runner.steps[-1], [attempt], step["review"],
                                    (lead_plan, worker_plan), reviewer)
    assert decision["decision"] == "independent"


def test_research_mode_still_refuses_review():
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(_config(research=True))
    assert refused.value.path == "flows.split.steps[0].review"
    assert "only a delegate step with mode: edit can be reviewed" in str(refused.value)


@pytest.mark.parametrize("key, value", [
    ("retries", 1), ("long_run", {"max_hours": 1}), ("on_result", {"pass": "review"}),
    ("write_policy", "edits"),
])
def test_a_reviewed_editing_step_still_refuses(key, value):
    config = _config()
    config["flows"]["split"]["steps"][0][key] = value
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(config)
    assert refused.value.path == f"flows.split.steps[0].{key}"


def test_worker_rounds_and_review_rounds_are_kept_apart():
    config = _config(max_rounds=2)
    config["flows"]["split"]["steps"][0]["delegate"]["max_rounds"] = 2
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(config)
    assert refused.value.path == "flows.split.steps[0].delegate.max_rounds"
    assert "review rounds are review.max_rounds" in str(refused.value)
    parsed = gy.parse(_config(max_rounds=2))["flows"]["split"]["steps"][0]
    assert parsed["delegate"]["max_rounds"] == 1 and parsed["review"]["max_rounds"] == 2


async def test_a_checked_or_owned_flow_still_refuses_it(repo):
    script = _two_rounds()
    runner = _runner(repo, script)
    runner.require_owned = True
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == "flow.delegate_verification_unavailable"
    assert script.launches == []


def test_the_dashboard_counts_every_round():
    from garuda.scenarios.compile import _limits

    flow = gy.parse(_config(max_rounds=2))["flows"]["split"]
    limits = _limits(flow)
    # (3 workers + 4 lead sessions) x 3 rounds + 2 more reviews + the reviewer step.
    assert limits["max_role_invocations"] == 7 * 3 + 2 + 1
    assert limits["review_pairs"] == 3
