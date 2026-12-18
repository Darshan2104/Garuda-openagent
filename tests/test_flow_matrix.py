"""The flow failure matrix (#1209): flow shapes x harness faults, six rules.

Each (shape, fault, target) runs the flow against the fake ACP agent's `fault` profile (no
model, no network), resumes it if it stopped, and checks six rules against Garuda's records
(``tests/flow_matrix.py``). A pair that breaks a rule on main is a strict expected failure in
``KNOWN_GAPS``, so fixing the engine turns it into a failure that asks for its entry's removal.

The default set runs always; the whole product runs with ``GARUDA_FLOW_MATRIX=full``.
"""

import dataclasses
import json
import re
import shutil
import subprocess

import pytest

from garuda.core.sessions import SessionStore
from garuda.flows import engine
from tests import flow_matrix as fm
from tests.test_runtime_cli import _hard_deadline, _pid_gone


@pytest.fixture(autouse=True)
def _simulated_confinement(fake_acp_confinement, monkeypatch):
    """Read-only ACP steps need a confinement image; the fixture simulates that boundary.
    Every wait is shortened (``infra_wait``'s clock), never a real sleep."""
    fm.shorten_waits(monkeypatch)


@pytest.mark.parametrize("shape, fault, target, protections", fm.all_params())
async def test_flow_matrix(tmp_path, monkeypatch, shape, fault, target, protections):
    env = fm.build_env(tmp_path, monkeypatch, shape, fault, target,
                       protections=protections == "on")
    with _hard_deadline(int(fm.BOUND * 4)):  # an outer guard; wait_for is the real bound
        records = await fm.run_pair(env)
    # No rule can hold of a fault that never fired: the target's prompt must have run.
    assert fm.fault_log(env.state_files[target]), "the target's turn was never reached"
    fm.assert_rules(records, (shape, fault, target))


@pytest.mark.parametrize("shape, fault, target", fm.interrupt_params())
async def test_flow_matrix_interrupt(tmp_path, monkeypatch, shape, fault, target):
    """SIGTERM to a real ``garuda flow run`` whose target is mid-turn, then ``flow resume``."""
    env = fm.interrupt_env(tmp_path, monkeypatch, shape, target)
    try:
        with _hard_deadline(int(fm.BOUND * 4)):
            records, reached = await fm.run_interrupt_pair(env)
        log = tmp_path / "flow-run.log"
        assert reached, ("the flow ended before its target's turn was reached: "
                         + (log.read_text()[-800:] if log.exists() else ""))
        fm.assert_rules(records, (shape, fault, target))
    finally:
        fm.kill_pids(fm.harness_pids(fm.Records(env=env, store=env.store, repo=env.repo,
                                                before={}, first=fm.Outcome())))


def test_every_known_gap_names_a_pair_of_the_matrix():
    assert set(fm.KNOWN_GAPS) <= set(fm.full_pairs()) | set(fm.interrupt_pairs())
    assert set(fm.DEFAULT_INTERRUPT_PAIRS) <= set(fm.interrupt_pairs())
    assert set(fm.DEFAULT_PAIRS) <= set(fm.full_pairs())
    for rule, issue, why in fm.KNOWN_GAPS.values():
        assert rule.startswith("rule ") and why and re.fullmatch(r"#\d+", issue)
    assert {f for _, f, _ in fm.DEFAULT_PAIRS} == set(fm.FAULTS)
    assert {s for s, _, _ in fm.DEFAULT_PAIRS} == set(fm.SHAPES)


def test_a_known_gap_may_break_only_its_own_rule(monkeypatch):
    """A strict xfail must not hide a second broken rule behind the known one."""
    pair = ("plain-step", "cut-off", "coder")
    assert fm.KNOWN_GAPS[pair][0] == "rule 2"
    monkeypatch.setattr(fm, "CHECKS", (lambda _records: ["rule 2: x"],))
    with pytest.raises(fm.RuleBroken):
        fm.assert_rules(None, pair)
    monkeypatch.setattr(fm, "CHECKS", (lambda _records: ["rule 2: x", "rule 5: y"],))
    with pytest.raises(AssertionError, match="rule 5"):
        fm.assert_rules(None, pair)
    monkeypatch.setattr(fm, "CHECKS", ())
    fm.assert_rules(None, pair)  # fixed: passes, and its strict xfail then reports XPASS
    with pytest.raises(AssertionError):
        monkeypatch.setattr(fm, "CHECKS", (lambda _records: ["rule 1: z"],))
        fm.assert_rules(None, ("one-step", "cut-off", "coder"))


def test_the_shapes_keep_the_packaged_definitions():
    from garuda.flows import packaged

    assert list(fm.SHAPES["reviewed-build"].steps) == packaged.FLOWS["plan-build-review"]["steps"]
    assert list(fm.SHAPES["parallel-merge"].steps) == packaged.FLOWS["dual-review"]["steps"]
    for flow, shape in fm.PACKAGED_SHAPES.items():
        assert list(fm.SHAPES[shape].steps) == packaged.FLOWS[flow]["steps"], flow


def test_every_packaged_flow_is_in_the_matrix_or_has_a_typed_reason():
    """A new packaged flow fails here until a shape runs it or a typed reason says why not."""
    from garuda.flows import packaged

    listed = set(fm.PACKAGED_SHAPES) | set(fm.PACKAGED_UNRUNNABLE)
    assert set(packaged.FLOWS) == listed, sorted(set(packaged.FLOWS) ^ listed)
    assert not set(fm.PACKAGED_SHAPES) & set(fm.PACKAGED_UNRUNNABLE)
    assert set(fm.PACKAGED_SHAPES.values()) <= set(fm.SHAPES)
    for flow, reason in fm.PACKAGED_UNRUNNABLE.items():
        assert reason.startswith(("config.", "flow.", "role.", "harness.")), (flow, reason)


@pytest.mark.xfail(strict=True, reason="#1203: rule 1: with flows.protections off, a silent "
                   "harness with no silence limit or deadline is never stopped, so the run "
                   "never ends")
async def test_a_silent_harness_with_no_limit_ends_the_run(tmp_path, monkeypatch):
    env = fm.build_env(tmp_path, monkeypatch, "one-step", "silent", "coder", limits={})
    before = fm.fingerprint(env.repo)
    first = await fm.run_bounded(env, bound=fm.HANG_BOUND)
    records = fm.Records(env=env, store=env.store, repo=env.repo, before=before, first=first)
    pids = fm.harness_pids(records)
    try:
        violations = fm.check_rule1(records)
    finally:  # an expected failure must not leak the harness it waited for
        fm.kill_pids(pids)
    assert all(_pid_gone(pid) for pid in pids)
    assert violations == []


# --- check the checker: each rule's checker catches a deliberate break -------------------------

def _scratch(records, tmp_path, name="scratch"):
    """Records that point at a copy of the session store, workspace and fake state files,
    so a deliberate break never touches the real store of the test (or another test's)."""
    dest = tmp_path / name
    dest.mkdir()
    shutil.copytree(records.store.root, dest / "sessions")
    shutil.copytree(records.repo, dest / "repo", symlinks=True)
    states = {}
    for role, path in records.env.state_files.items():
        states[role] = dest / f"{role}-state.json"
        shutil.copy(path, states[role])
    env = dataclasses.replace(records.env, state_files=states)
    return dataclasses.replace(records, env=env, store=SessionStore(dest / "sessions"),
                               repo=dest / "repo")


def _only(records, rule: int) -> list[str]:
    """The checkers' reports on ``records``: only ``rule`` may report, and it must."""
    reports = {n: check(records) for n, check in enumerate(fm.CHECKS, start=1)}
    assert reports[rule], f"rule {rule}'s checker missed the break"
    assert all(f"rule {rule}:" in v for v in reports[rule])
    assert {n: r for n, r in reports.items() if n != rule and r} == {}
    return reports[rule]


async def _passing(tmp_path, monkeypatch, shape, fault, target, *, fault_times=1):
    env = fm.build_env(tmp_path, monkeypatch, shape, fault, target, fault_times=fault_times)
    records = await fm.run_pair(env)
    assert fm.check_all(records) == []
    return records


def _journal_path(records):
    return engine.flow_dir(records.store, records.flow_session) / engine.JOURNAL


async def test_rule1_catches_a_stop_without_a_code_and_a_timeout(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "cut-off", "coder")
    broken = _scratch(records, tmp_path)
    broken.store.update_meta(broken.flow_session, {"flow_state": "stopped", "flow_stop": {}})
    assert "rule 1" in _only(broken, 1)[0]
    broken.store.update_meta(broken.flow_session, {"flow_stop": {"code": "flow.no_such_stop"}})
    _only(broken, 1)
    timed_out = dataclasses.replace(records, first=dataclasses.replace(records.first,
                                                                       timed_out=True))
    assert fm.check_rule1(timed_out) == ["rule 1: the run did not return within its bound"]


async def test_rule2_catches_a_done_receipt_that_lacks_the_declared_output(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "cut-off", "coder")
    broken = _scratch(records, tmp_path)
    path = engine.flow_dir(broken.store, broken.flow_session) / "receipts" / "work-1.json"
    receipt = json.loads(path.read_text())
    assert receipt["status"] == "done" and receipt["outputs"]
    receipt["outputs"] = []
    path.unlink()  # receipts are written read-only
    path.write_text(json.dumps(receipt))
    assert "rule 2" in _only(broken, 2)[0]


async def test_rule2_catches_a_done_receipt_with_no_turn_after_the_fault(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "cut-off", "coder")
    broken = _scratch(records, tmp_path)
    log = broken.env.state_files["coder"]
    state = json.loads(log.read_text())
    state["log"] = [e for e in state["log"] if e["faulted"]]  # the repair turn is not logged
    log.write_text(json.dumps(state))
    assert "rule 2" in _only(broken, 2)[0]


async def test_rule3_catches_a_second_intent_a_missing_order_and_unsettled_attempts(
        tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "exit-mid-turn", "coder")
    twice = _scratch(records, tmp_path, "twice")
    journal = _journal_path(twice)
    intent = next(e for e in engine.journal(twice.store, twice.flow_session)
                  if e["event"] == "intent" and e["attempt"] == 2)
    with journal.open("a") as handle:
        handle.write(json.dumps(intent) + "\n")
    assert "2 intents" in _only(twice, 3)[0]

    early = _scratch(records, tmp_path, "early")
    events = engine.journal(early.store, early.flow_session)
    swapped = [events[2], events[1], events[0], *events[3:]]  # intent 2, receipt 1, intent 1
    _journal_path(early).write_text("".join(json.dumps(e) + "\n" for e in swapped))
    assert "before the receipt" in " ".join(_only(early, 3))

    open_ = _scratch(records, tmp_path, "open")
    (engine.flow_dir(open_.store, open_.flow_session) / "receipts" / "work-2.json").unlink()
    assert "unsettled" in _only(open_, 3)[0]


async def test_rule4_catches_a_resume_that_replays_a_done_step(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "plan-build", "exit-mid-turn", "coder")
    assert records.resume is not None and "plan" in records.resume.done_steps
    broken = _scratch(records, tmp_path)
    flow_dir = engine.flow_dir(broken.store, broken.flow_session)
    receipt = json.loads((flow_dir / "receipts" / "plan-1.json").read_text())
    (flow_dir / "receipts" / "plan-2.json").write_text(json.dumps({**receipt, "attempt": 2}))
    with _journal_path(broken).open("a") as handle:  # a complete, ordered second attempt
        for event in ("intent", "receipt"):
            handle.write(json.dumps({"event": event, "step": "plan", "attempt": 2}) + "\n")
    assert "again after it was done" in _only(broken, 4)[0]
    # And a stopped flow that was never resumed is reported as well.
    unresumed = dataclasses.replace(records, resume=None)
    assert fm.check_rule4(unresumed) == ["rule 4: a stopped flow was not resumed"]


async def test_rule5_catches_a_live_harness_pid(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "cut-off", "coder")
    broken = _scratch(records, tmp_path)
    child = subprocess.Popen(["sleep", "60"])
    try:
        sid = next(iter(fm._step_sessions(broken)))
        broken.store.update_meta(sid, {"runtime_children": [{"pid": child.pid}]})
        assert str(child.pid) in _only(broken, 5)[0]
    finally:
        child.kill()
        child.wait()
    assert _pid_gone(child.pid)


async def test_rule5_catches_a_lingering_worktree_and_a_step_copy(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "one-step", "cut-off", "coder")
    broken = _scratch(records, tmp_path)
    subprocess.run(["git", "-C", str(broken.repo), "worktree", "add", "-q", "--detach",
                    str(tmp_path / "extra-tree")], check=True, capture_output=True)
    assert "2 git worktrees" in _only(broken, 5)[0]
    copy_dir = tmp_path / "step-copy"
    copy_dir.mkdir()
    again = _scratch(records, tmp_path, "again")
    again.store.update_meta(again.flow_session, {"step_copy": str(copy_dir)})
    assert "step copy still exists" in _only(again, 5)[0]


async def test_rule6_catches_a_change_to_the_workspace_of_a_read_only_flow(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "parallel-merge", "refusal", "reviewer",
                             fault_times=0)
    assert records.first.completed
    broken = _scratch(records, tmp_path)
    (broken.repo / "stray.txt").write_text("a read-only flow left this\n")
    assert "rule 6" in _only(broken, 6)[0]
    edited = _scratch(records, tmp_path, "edited")
    (edited.repo / "a.txt").write_text("changed\n")
    _only(edited, 6)


async def test_rule6_catches_sneaky_txt_left_by_a_read_only_step(tmp_path, monkeypatch):
    records = await _passing(tmp_path, monkeypatch, "plan-build", "refusal", "planner",
                             fault_times=0)
    broken = _scratch(records, tmp_path)
    broken = dataclasses.replace(
        broken, env=dataclasses.replace(broken.env, fault="denied-action", target="planner"))
    (broken.repo / "sneaky.txt").write_text("written despite the denial\n")
    assert "sneaky.txt" in _only(broken, 6)[0]
    # The same file from the coder (not a read-only step) is not rule 6's business.
    coder = dataclasses.replace(broken, env=dataclasses.replace(broken.env, target="coder"))
    assert fm.check_rule6(coder) == []

