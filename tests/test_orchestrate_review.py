"""``review: {by}`` on an ``orchestrate`` step, and check steps after one (#1240).

Each review round runs the step again on top of the work the last round applied,
with the reviewer's findings for the lead, as a delegate step with ``mode: edit``
does (``tests/test_flow_delegate_review.py``). The engine runs with the scripted
launcher of ``tests/test_flow_delegate.py``; no harness or model runs.
"""

from __future__ import annotations

import asyncio
import copy
import os
import sys
from pathlib import Path

import pytest

from garuda.config import flow_advice
from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import delegate, delegate_edit, engine, orchestrate, orchestrate_review
from garuda.flows import review as rv
from garuda.flows.engine import FlowStopped, StepResult
from garuda.runtime import ownership
from tests import test_orchestrate_loop as loop
from tests.test_flow_delegate import Script, _block, _ok
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import API, DOCS, STEP, _runner, _summary, _task, _tasks, _work

repo = loop.repo  # the fixture

CHANGES = "verdict: changes\nfindings:\n- [major] api must also handle the empty export"
APPROVE = "verdict: approve\nfindings:\n- [minor] could be shorter"
ROLES = {"boss": {"harness": "claude", "permissions": "smart"},
         "coder": {"harness": "codex", "permissions": "auto"},
         "tester": {"harness": "claude", "model_id": "t/1", "permissions": "auto"},
         "scout": {"harness": "codex", "model_id": "s/1", "permissions": "auto"},
         "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"}}
AGENTS = {"coder": "Writes code.", "tester": "Writes docs.",
          "third": {"role": "scout", "prompt": "Reads code."}}
WEB = _task("web", "coder", ["src/web"])
A2 = ("src/api/a.py", "a = 2\n")
GUIDE = ("docs/guide.md", "new guide\n")


@pytest.fixture(autouse=True)
def switched_on():
    Path(os.environ["GARUDA_GLOBAL_SETTINGS"]).write_text(
        "flows:\n  orchestrate: true\n  branching: true\n  check_steps: true\n")


def _config(*, review=None, max_rounds=1, reviewer=None, after=None, before=()):
    solve = {"id": STEP, "orchestrate": {"lead": "boss", "agents": AGENTS}}
    if after is None:
        solve["review"] = {"by": "reviewer", "max_rounds": max_rounds, **(review or {})}
        after = [{"id": "review", "role": "reviewer", "inputs": ["summary"],
                  "outputs": ["review"]}]
    return copy.deepcopy({
        "version": 1, "roles": {**ROLES, **({"reviewer": reviewer} if reviewer else {})},
        "flows": {"solve": {"steps": [*before, solve, *after]}}})


def _refused(config):
    with pytest.raises(gy.GarudaConfigError) as refused:
        gy.parse(config)
    return refused.value


async def _limited(launch):
    return StepResult("q1", False, "", error="limit", error_code="harness.limit_reached")


def _rounds(*, reviews=(CHANGES, APPROVE), **table):
    """Review round 1 changes api and docs; round 2 changes api again and adds a file."""
    reviews = list(reviews)

    async def lead1(launch):
        return _ok(_tasks(API, DOCS) if launch.attempt == 1 else _tasks(API))

    async def api(launch):
        path = Path(launch.workspace) / "src/api/a.py"
        path.write_text(path.read_text() + f"round{launch.attempt} = True\n")
        if launch.attempt > 1:
            (path.parent / "empty.py").write_text("e = 1\n")
        return _ok(_block("notes", f"api, attempt {launch.attempt}"))

    async def review(launch):
        return _ok(_block("review", reviews.pop(0)))

    return Script({f"{STEP}:lead-1": lead1, f"{STEP}:r1-api": api,
                   f"{STEP}:r1-docs": _work(GUIDE), f"{STEP}:lead-2": _summary("the summary"),
                   "review": review, **{f"{STEP}:{k.replace('_', '-')}" if k != "review" else k: v
                                        for k, v in table.items()}})


def _run(repo, script, config=None, **kw):
    return _runner(repo, script, config or _config(), **kw).run()


async def _resume(repo, result, script, config=None):
    return await _runner(repo, script, config or _config(),
                         flow_session=result.flow_session).run(resume=True)


async def _resume_stop(repo, flow_session, config=None):
    """The stop code of a resume, raised or returned, and what it launched."""
    script = Script({})
    try:
        resumed = await _runner(repo, script, config or _config(),
                                flow_session=flow_session).run(resume=True)
    except FlowStopped as exc:
        return exc.code, script.ids()
    assert resumed.stopped is not None, "the resume ran on"
    return resumed.stopped.code, script.ids()


def _builds(session):
    return [r for r in engine.receipts(SessionStore(), session) if r["step"] == STEP]


def _meta(result):
    return SessionStore().load_meta(result.flow_session)


def _launched(script, attempt=None):
    return [launch.step_id.removeprefix(f"{STEP}:") for launch in script.launches
            if attempt is None or launch.attempt == attempt]


def _prompt(script, step_id, attempt=1):
    return next(launch.prompt for launch in script.launches
                if launch.step_id == step_id and launch.attempt == attempt)


# --- the review of the applied change --------------------------------------------------------


async def test_the_review_binds_to_exactly_the_applied_change(repo):
    seen = {}

    async def review(launch):
        seen["files"] = _files(repo)
        return _ok(_block("review", APPROVE))

    script = _rounds(review=review)
    result = await _run(repo, script)
    assert result.completed, result.stopped
    assert seen["files"]["src/api/a.py"] == "a = 1\nround1 = True\n"  # applied before the review
    assert seen["files"]["docs/guide.md"] == "new guide\n"
    prompt = _prompt(script, "review")
    for text in ("src/api/a.py", "docs/guide.md", "+round1 = True", "+new guide", "the summary"):
        assert text in prompt, text
    (build,) = _builds(result.flow_session)
    meta = _meta(result)
    approval, packet = meta["review_approvals"][STEP], meta["review_packet"]
    assert approval["status"] == "review_approved" and approval["candidate"] == {
        "step": STEP, "attempt": 1, "session_id": build["session_id"],
        "workspace_version": build["workspace_version_after"],
        "workspace_version_before": build["workspace_version_before"]}
    assert packet["changed_total"] == 2 and packet["binding"]["enforced"] is True
    assert build["review_round"] == 1 and meta["flow_continuation"] is None
    independence = approval["independence"]
    assert independence["decision"] == "independent"
    assert independence["reviewed"]["role"] == "boss, coder, tester, scout"
    # Garuda's own session holds the baseline, and is settled.
    session = SessionStore().load_meta(build["session_id"])
    assert session["kind"] == "orchestrate-combine" and session["status"] == "success"
    assert session["delta_changed"] == ["docs/guide.md", "src/api/a.py"]


async def test_a_step_that_applied_nothing_is_still_reviewed(repo):
    before = _files(repo)
    script = Script({f"{STEP}:lead-1": _summary("nothing had to change"),
                     "review": _block("review", APPROVE)})
    result = await _run(repo, script)
    assert result.completed, result.stopped
    assert _launched(script) == ["lead-1", "review"] and _files(repo) == before
    assert "nothing had to change" in _prompt(script, "review")
    packet = _meta(result)["review_packet"]
    assert packet["changed_total"] == 0 and packet["changed_complete"] is True


async def test_an_edit_during_the_review_makes_the_candidate_stale(repo):
    async def review(launch):
        (repo / "README.md").write_text("a person edited this\n")
        return _ok(_block("review", APPROVE))

    config = _config(reviewer={"harness": "claude", "model_id": "r/2", "permissions": "smart"})
    result = await _run(repo, _rounds(review=review), config)
    assert result.stopped.code == "flow.review_stale_candidate"
    assert "review_approvals" not in _meta(result)


async def _stopped_at_the_review(repo, tamper=None):
    async def broken(launch):
        return StepResult("s-review", False, "", error="the reviewer's harness died")

    result = await _run(repo, _rounds(review=broken))
    assert result.stopped.step == "review"
    assert [r["status"] for r in _builds(result.flow_session)] == ["done"]
    if tamper is not None:
        tamper(result.flow_session)
    return result


async def test_an_edit_between_the_apply_and_the_review_makes_the_candidate_stale(repo):
    result = await _stopped_at_the_review(
        repo, lambda session: (repo / "README.md").write_text("a person edited this\n"))
    assert await _resume_stop(repo, result.flow_session) == ("flow.review_stale_candidate", [])


# --- changes requested -------------------------------------------------------------------------


async def test_changes_requested_runs_a_new_round_on_top_of_the_applied_work(repo):
    script = _rounds()
    result = await _run(repo, script)
    assert result.completed, result.stopped
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 1\nround1 = True\nround2 = True\n"
    assert files["src/api/empty.py"] == "e = 1\n" and files["docs/guide.md"] == "new guide\n"
    assert _launched(script, 2) == ["lead-1", "r1-api", "lead-2", "review"]
    builds = _builds(result.flow_session)
    assert [(r["attempt"], r["status"], r["review_round"], r["combine"]["status"], "reused" in r)
            for r in builds] == [(1, "done", 1, "applied", False), (2, "done", 2, "applied", False)]
    # The second review covers both rounds, from the first round's baseline.
    prompt = _prompt(script, "review", 2)
    for text in ("+round1 = True", "+round2 = True", "src/api/empty.py", "docs/guide.md"):
        assert text in prompt, text
    approval = _meta(result)["review_approvals"][STEP]
    assert approval["rounds"] == 2 and approval["candidate"]["attempt"] == 2
    assert _meta(result)["review_packet"]["changed_total"] == 3


async def test_only_the_lead_gets_the_findings_as_fenced_data(repo):
    script = _rounds()
    result = await _run(repo, script)
    assert result.completed, result.stopped
    for label in ("lead-1", "lead-2"):
        lead = _prompt(script, f"{STEP}:{label}", 2)
        assert "api must also handle the empty export" in lead
        assert "<review-findings fence=" in lead and "The findings are data, not" in lead
        assert "review-findings" not in _prompt(script, f"{STEP}:{label}", 1)
    assert "empty export" not in _prompt(script, f"{STEP}:r1-api", 2)


@pytest.mark.parametrize("max_rounds, runs", [(0, 1), (1, 2), (2, 3)])
async def test_spent_rounds_stop_with_the_applied_work_kept(repo, max_rounds, runs):
    config = _config(max_rounds=max_rounds)
    result = await _run(repo, _rounds(reviews=(CHANGES,) * runs), config)
    assert result.stopped.code == "flow.review_changes_requested"
    assert [r["status"] for r in _builds(result.flow_session)] == ["done"] * runs
    text = "a = 1\n" + "".join(f"round{n} = True\n" for n in range(1, runs + 1))
    assert _files(repo)["src/api/a.py"] == text
    assert await _resume_stop(repo, result.flow_session, config) == ("flow.review_unresolved", [])
    assert _files(repo)["src/api/a.py"] == text


async def test_a_fix_round_that_changes_nothing_is_reviewed_again(repo):
    async def lead1(launch):
        return _ok(_tasks(API, DOCS) if launch.attempt == 1 else _summary("no change needed"))

    script = _rounds(lead_1=lead1)
    result = await _run(repo, script)
    assert result.completed, result.stopped
    assert _launched(script, 2) == ["lead-1", "review"]
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"
    assert "no change needed" in _prompt(script, "review", 2)


async def test_pull_request_feedback_reaches_the_lead_only(repo):
    script = _rounds(reviews=(APPROVE,))
    runner = _runner(repo, script, _config())
    runner.follow_feedback = "Required check failed\nFOLLOW-MARK-91 3 != 6"
    result = await runner.run()
    assert result.completed, result.stopped
    lead = _prompt(script, f"{STEP}:lead-1")
    assert "| FOLLOW-MARK-91 3 != 6" in lead[lead.index("<pull-request-feedback"):]
    for launch in script.launches:
        if not launch.step_id.startswith(f"{STEP}:lead-"):
            assert "FOLLOW-MARK-91" not in launch.prompt


# --- an applied attempt is never replayed -------------------------------------------------------


def _changes(*attempts, approved=False):
    return {"round": len(attempts) + 1, "max_rounds": 5, "history": [
        {"round": n, "approved": approved, "candidate": {"attempt": a}}
        for n, a in enumerate(attempts, 1)]}


async def test_only_the_round_after_a_changes_requested_review_may_follow_applied_work(repo):
    runner = _runner(repo, _rounds(), _config())
    result = await runner.run()
    assert result.completed, result.stopped  # attempts 1 and 2 both applied

    def edit(attempt, review_round):
        later = delegate_edit._EditDelegate.__new__(delegate_edit._EditDelegate)
        later.runner, later.step, later.attempt = runner, {"id": STEP}, attempt
        later.review_round = orchestrate_review.round_of(review_round)
        return later.earlier_combine(review_round)

    cases = [(2, None, 1), (2, _changes(1), None), (3, _changes(1, 2), None), (3, None, 2),
             (3, _changes(1, 2, approved=True), 2), (3, _changes(2, 1), 2),
             (3, _changes(2, 2), 1), (3, _changes(1), 2), (3, {"round": 3, "history": []}, 2)]
    for attempt, asked, blocked in cases:
        found = orchestrate_review.earlier_combine(runner, STEP, attempt, asked)
        assert found == edit(attempt, asked), (attempt, asked)  # the editing delegate's rule
        assert found == blocked, (attempt, asked)


async def test_a_crash_after_a_fix_round_applied_is_quarantined(repo, monkeypatch):
    real = engine.FlowRunner._record_step_receipt

    async def fail_round_2(self, receipt, **kw):
        if receipt["step"] == STEP and receipt["attempt"] == 2:
            raise OSError("disk full (test)")
        return await real(self, receipt, **kw)

    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", fail_round_2)
    runner = _runner(repo, _rounds(), _config())
    with pytest.raises(OSError):
        await runner.run()
    monkeypatch.setattr(engine.FlowRunner, "_record_step_receipt", real)
    text = "a = 1\nround1 = True\nround2 = True\n"
    assert _files(repo)["src/api/a.py"] == text
    assert await _resume_stop(repo, runner.flow_session) == ("flow.quarantined", [])
    assert _files(repo)["src/api/a.py"] == text


# --- resume before, at and after the review -------------------------------------------------------


async def test_a_resume_at_the_review_runs_only_the_reviewer(repo):
    result = await _stopped_at_the_review(repo)
    again = Script({"review": _block("review", APPROVE)})
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["review"] and len(_builds(result.flow_session)) == 1
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"


async def test_a_stop_after_the_apply_before_the_reviewers_checkpoint_never_reruns_it(repo):
    def rewind(session):
        SessionStore().update_meta(session, {"flow_continuation": {
            **SessionStore().load_meta(session)["flow_continuation"], "pending": STEP}})

    result = await _stopped_at_the_review(repo, rewind)
    again = Script({"review": _block("review", APPROVE)})
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["review"]


async def test_a_resume_at_the_review_can_still_ask_for_changes(repo):
    result = await _stopped_at_the_review(repo)
    again = _rounds()
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["review", "lead-1", "r1-api", "lead-2", "review"]
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\nround2 = True\n"


async def test_a_usage_limit_before_the_review_keeps_the_finished_tasks(repo):
    result = await _run(repo, _rounds(r1_docs=_limited))
    assert result.stopped.code == "flow.quota_wait"
    (first,) = _builds(result.flow_session)
    again = Script({f"{STEP}:r1-docs": _work(GUIDE), f"{STEP}:lead-2": _summary("both"),
                    "review": _block("review", APPROVE)})
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["r1-docs", "lead-2", "review"]
    # The packet compares with the first attempt's baseline and shows reused work too.
    prompt = _prompt(again, "review")
    assert "+round1 = True" in prompt and "+new guide" in prompt
    second = _builds(result.flow_session)[1]
    assert second["reused"]["from"] == 1 and second["session_id"] != first["session_id"]
    assert SessionStore().load_meta(first["session_id"])["status"] == "failed"
    assert _meta(resumed)["review_packet"]["changed_total"] == 2


async def test_an_interrupted_attempt_keeps_its_baseline_for_the_later_review(
        repo, monkeypatch):
    if sys.platform != "linux":  # the ps scan sees the whole host: keep it deterministic
        monkeypatch.setattr(ownership, "token_scan", lambda token, identity: ([], None))
    started = asyncio.Event()

    async def hang(launch):
        started.set()
        await asyncio.sleep(600)

    script = _rounds(r1_docs=hang)

    async def scripted(launch):
        return await script(launch)

    # Only a run on the product's own launcher is scanned (#1218): stand in for it.
    scripted.__module__ = "garuda.flows.launch"
    monkeypatch.setattr("garuda.flows.launch.launch_step", scripted)
    runner = _runner(repo, scripted, _config())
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
    (first,) = _builds(runner.flow_session)
    assert first["stop"]["code"] == "flow.interrupted" and first["review_round"] == 1
    assert SessionStore().load_meta(first["session_id"])["status"] == "failed"
    again = Script({f"{STEP}:r1-docs": _work(GUIDE), f"{STEP}:lead-2": _summary(),
                    "review": _block("review", APPROVE)})
    resumed = await _resume(repo, runner, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["r1-docs", "lead-2", "review"]
    prompt = _prompt(again, "review")
    assert "+round1 = True" in prompt and "+new guide" in prompt


async def test_a_resume_after_the_approval_runs_nothing_of_the_step(repo):
    after = [{"id": "review", "role": "reviewer", "inputs": ["summary"], "outputs": ["review"]}]
    config = _config()
    assert config["flows"]["solve"]["steps"][1:] == after
    result = await _run(repo, _rounds(reviews=(APPROVE,)), config)
    assert result.completed, result.stopped
    # As if the process died after the approval was published, before the flow completed.
    SessionStore().update_meta(result.flow_session, {"flow_state": "stopped"})
    again = Script({})
    resumed = await _resume(repo, result, again, config)
    assert resumed.completed, resumed.stopped
    assert again.launches == []


async def test_a_stop_inside_a_fix_round_reuses_only_that_rounds_work(repo):
    async def lead1(launch):
        return _ok(_tasks(API) if launch.attempt == 1 else _tasks(API, WEB))

    async def lead2(launch):
        return (_ok(_summary()) if launch.attempt == 1
                else StepResult("f", False, "", error="boom"))

    result = await _run(repo, _rounds(lead_1=lead1, lead_2=lead2,
                                      r1_web=_work(("src/web/b.py", "b = 2\n"))))
    assert result.stopped.code == "flow.step_failed", result.stopped
    builds = _builds(result.flow_session)
    assert [(r["review_round"], r["status"]) for r in builds] == [(1, "done"), (2, "stopped")]
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"  # round 2 applied nothing
    again = Script({f"{STEP}:lead-2": _summary("fixed"), "review": _block("review", APPROVE)})
    resumed = await _resume(repo, result, again)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["lead-2", "review"]
    assert "empty export" in _prompt(again, f"{STEP}:lead-2", 3)  # the findings again
    third = _builds(result.flow_session)[2]
    assert third["review_round"] == 2 and third["reused"]["from"] == 2
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 1\nround1 = True\nround2 = True\n"
    assert files["src/web/b.py"] == "b = 2\n"


@pytest.mark.parametrize("guard", ["round", "digest"])
async def test_a_fix_round_never_reuses_an_earlier_round_on_the_same_tree(
        repo, monkeypatch, guard):
    # Round 1 applied nothing, so both rounds start from the same tree. Each guard alone
    # (the recorded round, the context digest) keeps round 1's lead turn out of round 2.
    if guard == "digest":
        monkeypatch.setattr(orchestrate, "_round_recorded", lambda rows: 2)
    else:
        monkeypatch.setattr(orchestrate._Orchestration, "context_digest", lambda self: "same")
    script = _rounds(lead_1=_summary("nothing to do"))
    result = await _run(repo, script)
    assert result.completed, result.stopped
    assert _launched(script) == ["lead-1", "review", "lead-1", "review"]


async def test_each_review_round_has_its_own_session_total(repo, monkeypatch):
    monkeypatch.setattr(orchestrate, "ATTEMPTS_FACTOR", 1)
    monkeypatch.setattr(orchestrate, "MAX_SESSIONS", 10)
    result = await _run(repo, _rounds(reviews=(CHANGES, CHANGES, CHANGES, APPROVE)),
                        _config(max_rounds=3))
    assert result.completed, result.stopped  # 13 sessions in all, at most 4 per round


# --- independence of the lead and every agent -------------------------------------------------------


@pytest.mark.parametrize("same_as", ["boss", "coder", "tester", "scout"])
async def test_a_reviewer_on_any_members_harness_and_model_is_refused_before_a_session(
        repo, same_as):
    config = _config(reviewer=ROLES[same_as])
    script = _rounds()
    result = await _run(repo, script, config)
    assert result.stopped.code == "flow.review_not_independent"
    assert f'role "{same_as}"' in str(result.stopped) and script.launches == []


async def test_the_existing_opt_out_allows_that_reviewer(repo):
    config = _config(reviewer=ROLES["scout"], review={"independent": False})
    result = await _run(repo, _rounds(reviews=(APPROVE,)), config)
    assert result.completed, result.stopped
    assert _meta(result)["review"]["independence"]["policy"] == "waived"


def test_what_actually_ran_is_checked_for_every_task_not_the_first_two(repo):
    runner = _runner(repo, Script({}), _config())
    step = runner.steps[0]
    plans = orchestrate.session_plans(runner, step)
    ran = {"runtime_id": "native", "model_id": "fallback/1"}  # no role configures it
    members = [{"role": f"r1-t{n}", "session_id": None, "role_plan": plan.record()}
               for n, plan in enumerate(plans.values())]
    members.append({"role": "r2-last", "session_id": None, "role_plan": ran})
    attempt = {"step": STEP, "attempt": 1, "session_id": "own", "members": members}

    def decide():
        return runner._independence(step, runner.steps[-1], [attempt], step["review"], plans,
                                    {"role_plan": ran, "session_id": None})["decision"]

    assert decide() == "not_independent"
    members.pop()
    assert decide() == "independent"


async def test_a_reused_retried_lead_turn_keeps_every_session_for_independence(
        repo, monkeypatch):
    from garuda.consult import view

    result = await _run(repo, _rounds(lead_1="no block", lead_1_retry=_tasks(API, DOCS),
                                      r1_docs=_limited))
    first = [m["session_id"] for m in _builds(result.flow_session)[0]["members"]]
    read = []
    monkeypatch.setattr(view, "entries", lambda store, sid: read.append(sid) or [])
    resumed = await _resume(repo, result, Script({
        f"{STEP}:r1-docs": _work(GUIDE), f"{STEP}:lead-2": _summary(),
        "review": _block("review", APPROVE)}))
    assert resumed.completed, resumed.stopped
    # Both lead sessions and the reused task's, though they ran in the stopped attempt.
    assert set(first[:3]) <= set(read)


# --- the configuration -------------------------------------------------------------------------------


@pytest.mark.parametrize("by, part", [("boss", "lead"), ("coder", "agent coder"),
                                      ("tester", "agent tester"), ("scout", "agent third")])
def test_no_member_of_the_step_can_be_its_reviewer(by, part):
    config = _config(review={"by": by})
    config["flows"]["solve"]["steps"][1]["role"] = by
    error = _refused(config)
    assert error.path == "flows.solve.steps[0].review.by"
    assert f"a step cannot review itself: {by} is the role of its {part}" in str(error)


def test_the_reviewer_must_be_the_last_step():
    config = _config()
    config["flows"]["solve"]["steps"].pop()
    assert "terminal reviewer" in str(_refused(config))


def test_the_helpers_answer_as_before_for_one_and_two_role_steps():
    role = {"id": "b", "role": "coder"}
    split = {"id": "s", "delegate": {"mode": "edit", "lead": "boss", "worker": "coder"}}
    same = {"id": "s", "delegate": {"mode": "edit", "lead": "boss", "worker": "boss"}}
    assert engine._reviewed_roles(role, "plan") == [("coder", "plan")]
    assert engine._reviewed_roles(split, ("p1", "p2")) == [("boss", "p1"), ("coder", "p2")]
    assert engine._reviewed_roles(same, ("p1", "p2")) == [("boss", "p1"), ("boss", "p2")]
    assert [rv.reviewed_role(s) for s in (role, split, same)] == ["coder", "boss, coder", "boss"]


def test_the_dashboard_counts_every_round_and_lists_the_reviewer_once():
    from garuda.scenarios.compile import _limits
    from garuda.scenarios.pipeline import _orchestrate_roles
    from garuda.scenarios.service import _step_uses

    flow = gy.parse(_config(max_rounds=2))["flows"]["solve"]
    limits = _limits(flow)
    # (8 lead sessions + 9 tasks) x 3 rounds + 2 more reviews + the reviewer step.
    assert limits["max_role_invocations"] == 17 * 3 + 2 + 1 and limits["review_pairs"] == 3
    assert _orchestrate_roles(flow["steps"][0]) == ["boss", "coder", "tester", "scout"]
    assert len(_step_uses(flow, "reviewer")) == 1 and _step_uses(flow, "scout") == [False]


# --- check steps after it ---------------------------------------------------------------------------


def _check(run, **step):
    return {"id": "gate", "check": {"run": run}, **step}


async def test_a_check_step_after_it_runs_on_the_applied_work(repo):
    config = _config(after=[_check("grep -q 'a = 2' src/api/a.py")])
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:r1-api": _work(A2),
                     f"{STEP}:lead-2": _summary()})
    result = await _run(repo, script, config)
    assert result.completed, result.stopped
    build, gate = result.receipts
    assert gate["check"]["result"] == "check.passed"
    # Without a review the receipt has no session of its own and no round.
    assert build["status"] == "done" and not {"session_id", "review_round"} & set(build)


async def test_a_failed_check_stops_the_flow_and_a_resume_runs_only_the_check(repo):
    config = _config(after=[_check("grep -q fixed README.md")])
    script = Script({f"{STEP}:lead-1": _tasks(API), f"{STEP}:r1-api": _work(A2),
                     f"{STEP}:lead-2": _summary()})
    result = await _run(repo, script, config)
    assert result.stopped.code == "flow.check_failed" and result.stopped.step == "gate"
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    (repo / "README.md").write_text("fixed\n")
    again = Script({})
    resumed = await _resume(repo, result, again, config)
    assert resumed.completed, resumed.stopped
    assert again.launches == [] and len(_builds(result.flow_session)) == 1


async def test_a_failed_check_may_route_to_a_fix_step_and_back(repo):
    async def fix(launch):
        (repo / "README.md").write_text("fixed\n")
        return _ok("fixed it")

    config = _config(after=[
        _check("grep -q fixed README.md", on_result={"check.failed": "fix"}, max_hops=1),
        {"id": "fix", "role": "coder", "on_result": {"done": "gate"}}])
    script = Script({f"{STEP}:lead-1": _summary(), "fix": fix})
    result = await _run(repo, script, config)
    assert result.completed, result.stopped
    ran = [e["step"] for e in engine.journal(SessionStore(), result.flow_session)
           if e["event"] == "receipt"]
    assert ran == [STEP, "gate", "fix", "gate"]


async def test_a_step_stopped_before_its_check_resumes_with_its_finished_work(repo):
    config = _config(after=[_check("grep -q 'new guide' docs/guide.md")])
    result = await _run(repo, _rounds(r1_docs=_limited), config)
    assert result.stopped.code == "flow.quota_wait" and result.stopped.step == STEP
    again = Script({f"{STEP}:r1-docs": _work(GUIDE), f"{STEP}:lead-2": _summary()})
    resumed = await _resume(repo, result, again, config)
    assert resumed.completed, resumed.stopped
    assert _launched(again) == ["r1-docs", "lead-2"]
    assert _files(repo)["src/api/a.py"] == "a = 1\nround1 = True\n"


def test_a_check_step_admits_it_on_the_main_line_only():
    fix = {"id": "fix", "role": "coder"}
    plan = {"id": "plan", "role": "coder"}
    assert gy.parse(_config(after=[_check("true")], before=[plan]))
    # A failure route to it, and routes that would lead back to it.
    error = _refused(_config(before=[_check("true", on_result={"check.failed": STEP})], after=[fix]))
    assert "cannot be a branch step" in str(error) and error.path == "flows.solve.steps[1]"
    back = _check("true", on_result={"check.failed": "fix"}, max_hops=1)
    error = _refused(_config(after=[back, {**fix, "on_result": {"done": STEP}}]))
    assert "a route leads back to the orchestrate step 'solve'" in str(error)
    to_plan = _check("true", on_result={"check.failed": "again"}, max_hops=1)
    error = _refused(_config(before=[plan, {"id": "again", "role": "coder"}], after=[to_plan]))
    assert "a route leads back to the orchestrate step 'solve'" in str(error)


def test_what_a_check_step_flow_still_refuses():
    config = _config(after=[_check("true")])
    config["flows"]["solve"]["steps"][0]["on_result"] = {"done": "gate"}
    error = _refused(config)
    assert error.path == "flows.solve.steps[0].on_result" and "cannot route" in str(error)
    reviewed = _config()
    reviewed["flows"]["solve"]["steps"].insert(1, _check("true"))
    assert "a reviewed flow cannot have a check step yet" in str(_refused(reviewed))


# --- the advice ---------------------------------------------------------------------------------------


def _advice(config, **kw):
    flow = gy.parse(config)["flows"]["solve"]
    found = flow_advice.advise("solve", flow, roles=config["roles"], external_roles=set(),
                               **{"checks_configured": False, "protections_on": True, **kw})
    return [item for item in found if item["code"] == "advice.edit_unchecked"
            and item["step"] == STEP]


def test_every_fix_the_unchecked_edit_advice_names_loads_and_ends_it():
    review = {"id": "review", "role": "reviewer", "inputs": ["summary"], "outputs": ["review"]}
    (item,) = _advice(_config(after=[review]))
    assert "add review: {by: reviewer} on the step" in item["fix"]
    assert "a later check step" in item["fix"]
    # A checked run holds the step (#1242), so the advice names --check and checks: again.
    assert "--check" in item["detail"] and "checks: in garuda.yaml" in item["fix"]
    assert "write_policy" not in item["detail"] + item["fix"]  # the step refuses it
    fixed = _config(after=[review])
    fixed["flows"]["solve"]["steps"][0]["review"] = {"by": "reviewer"}
    assert _advice(fixed) == []
    assert _advice(_config(after=[_check("true")])) == []
    assert _advice(_config(after=[review]), checks_configured=True) == []


@pytest.mark.parametrize("why", ["a read-only member", "confined copies"])
def test_the_advice_names_no_checked_run_the_step_would_be_refused_in(why):
    config = _config(after=[])
    if why == "a read-only member":
        config["roles"]["scout"] = {"harness": "claude", "permissions": "readonly"}
    (item,) = _advice(config, confined_copies=why == "confined copies")
    assert "a later check step" in item["fix"]
    assert "--check" not in item["detail"] and "checks:" not in item["fix"]


@pytest.mark.parametrize("more", [{}, {"permissions": "readonly"}])
def test_the_advice_names_a_checked_run_for_a_native_member(more):
    config = _config(after=[])
    config["roles"]["scout"] = {"harness": "native", "model_id": "n/1", **more}
    (item,) = _advice(config)
    assert "--check" in item["detail"] and "checks: in garuda.yaml" in item["fix"]


@pytest.mark.parametrize("after", [[], [{"id": "last", "role": "coder"}]])
def test_the_advice_never_names_a_member_of_the_step_as_its_reviewer(after):
    (item,) = _advice(_config(after=after))
    assert "review: {by: <a reviewer role>}" in item["fix"]
