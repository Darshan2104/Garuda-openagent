"""Whether a ``patch`` step changed anything, as Garuda measured it (#1205, ``flows.protections``).

Switch on: the settled attempt's receipt says ``change`` (changed, unchanged, unknown), a later
step reading the patch gets one ``[garuda]`` line when it is ``unchanged``, and the review
packet of a step that declares ``patch`` carries ``patch_change``. Switch off: nothing changes.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

import asyncio
import json
import uuid

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, patch_change
from garuda.flows import review as rv
from garuda.flows.engine import FlowRunner, StepResult
from garuda.flows.launch import launch_step
from tests.test_long_step import (  # noqa: F401  (repo is a fixture)
    _block,
    _git,
    _install,
    _log,
    repo,
)
from tests.test_step_cut_off import _on

UNCHANGED_LINE = "[garuda] Garuda measured no change in the workspace by step `build`"
STEPS = [{"id": "build", "role": "coder", "outputs": ["patch"]},
         {"id": "check", "role": "coder", "inputs": ["patch"], "outputs": ["summary"]}]


def _flow(repo, seen, *, steps=STEPS, roles=None, launcher=None):
    config = {"version": 1, "roles": roles or {"coder": {"harness": "fakeacp"}},
              "flows": {"one": {"steps": steps}}}
    resolved = gy.resolve(gy.parse(config), None)
    flow = json.loads(json.dumps(resolved.config["flows"]["one"]))

    async def wrap(launch):
        seen.append((launch.step_id, launch.attempt, launch.prompt))
        return await (launcher or launch_step)(launch)

    return FlowRunner(SessionStore(), repo, "one", flow, resolved, task="build it", launcher=wrap)


def _receipts(result):
    return {(r["step"], r["attempt"]): r
            for r in engine.receipts(SessionStore(), result.flow_session)}


def _check_prompt(seen):
    prompts = [p for step, _, p in seen if step == "check"]
    assert len(prompts) == 1
    return prompts[0]


def _show(result, monkeypatch, capsys):
    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session)
    assert code == 0
    return out


# --- switch on -----------------------------------------------------------------------------

async def test_a_patch_with_no_change_is_unchanged_and_the_next_step_is_told_once(
        repo, tmp_path, monkeypatch, capsys):
    _on(tmp_path, monkeypatch, "artifacts")
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed and result.stopped is None  # nothing routes on it
    done = _receipts(result)
    assert done[("build", 1)]["status"] == "done" and done[("build", 1)]["change"] == "unchanged"
    assert "change" not in done[("check", 1)]  # no patch output
    prompt = _check_prompt(seen)
    assert prompt.count(UNCHANGED_LINE) == 1
    assert "end of attempt 1" in prompt and "git-ignored files are not measured" in prompt
    assert [e["event"] for e in engine.journal(SessionStore(), result.flow_session)] \
        == ["intent", "receipt"] * 2
    assert "change: unchanged" in await asyncio.to_thread(_show, result, monkeypatch, capsys)


async def test_a_patch_with_a_change_is_changed_and_adds_no_line(
        repo, tmp_path, monkeypatch, capsys):
    _on(tmp_path, monkeypatch, "multi-turn", "--outputs-on", "1", "--writes-until", "1")
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed, result.stopped
    assert _receipts(result)[("build", 1)]["change"] == "changed"
    assert UNCHANGED_LINE not in _check_prompt(seen)
    assert "change: changed" in await asyncio.to_thread(_show, result, monkeypatch, capsys)


async def test_only_git_ignored_files_changed_measure_unchanged_and_the_wording_is_true(
        repo, tmp_path, monkeypatch):
    # The change list is `git status` without --ignored: an ignored file is never in it, so a step
    # that changed only ignored files measures `unchanged`, and every fact says what is not measured.
    (repo / ".gitignore").write_text("build/\n")
    _git(repo, "add", ".")
    _git(repo, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "ignore")
    _on(tmp_path, monkeypatch, "multi-turn", "--outputs-on", "1", "--write-file", "build/out.log")
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed, result.stopped
    assert (repo / "build" / "out.log").exists()
    assert _receipts(result)[("build", 1)]["change"] == "unchanged"
    prompt = _check_prompt(seen)
    assert prompt.count(UNCHANGED_LINE) == 1
    assert patch_change.SCOPE == "git-ignored files are not measured" and patch_change.SCOPE in prompt
    assert patch_change.SCOPE in patch_change.PACKET_UNCHANGED_LINE


async def test_python_bytecode_caches_count_as_a_change(repo, tmp_path, monkeypatch):
    # The raw change list keeps bytecode caches (the packet only hides them from `files`).
    _on(tmp_path, monkeypatch, "multi-turn", "--outputs-on", "1", "--write-file",
        "pkg/__pycache__/m.cpython-312.pyc")
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed, result.stopped
    assert _receipts(result)[("build", 1)]["change"] == "changed"
    assert UNCHANGED_LINE not in _check_prompt(seen)


async def test_an_unmeasurable_change_is_unknown_never_unchanged(repo, tmp_path, monkeypatch):
    _on(tmp_path, monkeypatch, "artifacts")
    monkeypatch.setattr("garuda.workspace.evidence.changed_since_baseline",
                        lambda *a, **k: None)
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed, result.stopped
    assert _receipts(result)[("build", 1)]["change"] == "unknown"
    assert all("no change" not in p for _, _, p in seen)


def test_an_error_while_measuring_is_unknown(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr("garuda.workspace.evidence.changed_since_baseline", boom)
    assert patch_change.measure(None, "s", ".") == "unknown"
    assert [patch_change.classify(c) for c in (None, [], ["a"])] \
        == ["unknown", "unchanged", "changed"]


# --- review ----------------------------------------------------------------------------------

REVIEW_ROLES = {
    "coder": {"harness": "fakeacp"},
    "reviewer": {"harness": "native", "model_id": "r/1", "write_policy": "no-edits"},
}
REVIEW_STEPS = [
    {"id": "build", "role": "coder", "outputs": ["patch"],
     "review": {"by": "reviewer", "max_rounds": 2}},
    {"id": "review", "role": "reviewer", "inputs": ["patch"], "outputs": ["review"]},
]
CHANGES = "verdict: changes\nfindings:\n- [major] the loop never ends"
APPROVE = "verdict: approve\nfindings:\n- none."


def _reviewer(reviews):
    async def launcher(launch):
        if launch.step_id != "review":
            return await launch_step(launch)
        return StepResult(str(uuid.uuid4()), True, _block("review", reviews.pop(0)))

    return launcher


def _packets(seen):
    out = {}
    for step, attempt, prompt in seen:
        if step == "review":
            body = prompt.split('<review-packet', 1)[1].split("\n| ", 1)[1].split("\n", 1)[0]
            out[attempt] = json.loads(body)
    return out


async def test_a_review_round_two_that_changes_nothing_is_still_changed(
        repo, tmp_path, monkeypatch):
    _on(tmp_path, monkeypatch, "multi-turn", "--outputs-on", "1", "--writes-until", "1")
    seen = []
    runner = _flow(repo, seen, steps=REVIEW_STEPS, roles=REVIEW_ROLES,
                   launcher=_reviewer([CHANGES, APPROVE]))
    result = await asyncio.wait_for(runner.run(), 180)
    assert result.completed, result.stopped
    done = _receipts(result)
    assert done[("build", 1)]["change"] == "changed"
    assert done[("build", 2)]["change"] == "changed"  # from the first attempt's baseline
    assert [p["patch_change"] for p in _packets(seen).values()] == ["changed", "changed"]
    assert all(UNCHANGED_LINE not in p for _, _, p in seen)


async def test_the_packet_says_unchanged_and_the_reviewer_prompt_a_garuda_line(
        repo, tmp_path, monkeypatch):
    _on(tmp_path, monkeypatch, "artifacts")
    seen = []
    runner = _flow(repo, seen, steps=REVIEW_STEPS, roles=REVIEW_ROLES,
                   launcher=_reviewer([APPROVE]))
    result = await asyncio.wait_for(runner.run(), 180)
    assert result.completed, result.stopped
    assert _receipts(result)[("build", 1)]["change"] == "unchanged"
    packet, = _packets(seen).values()
    assert packet["patch_change"] == "unchanged"
    reviewer_prompt = next(p for s, _, p in seen if s == "review")
    assert patch_change.PACKET_UNCHANGED_LINE in reviewer_prompt
    assert reviewer_prompt.count(patch_change.PACKET_UNCHANGED_LINE) == 1
    assert UNCHANGED_LINE not in reviewer_prompt  # the packet line only, not the input fact


def _packet(**kw):
    return rv.build_packet(
        task="t", step={"id": "build"}, reviewer={"id": "review", "role": "reviewer"},
        spec={"max_rounds": 1}, candidate={"step": "build"}, changed=[], reviewer_plan=None,
        no_edits=True, **kw)


def test_the_packet_key_is_digested_and_absent_without_it():
    plain, unchanged = _packet(), _packet(patch_change="unchanged")
    assert "patch_change" not in plain and unchanged["patch_change"] == "unchanged"
    assert plain["digest"] != unchanged["digest"]
    assert _packet(patch_change=None) == plain  # byte-identical with the switch off


# --- switch off ------------------------------------------------------------------------------

async def test_switch_off_nothing_changes(repo, tmp_path, monkeypatch, capsys):
    _install(tmp_path, monkeypatch, "artifacts")  # flows.protections is not set
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen).run(), 120)
    assert result.completed, result.stopped
    assert all("change" not in r for r in _receipts(result).values())
    prompt = _check_prompt(seen)
    assert "Garuda measured no change" not in prompt
    assert "change:" not in await asyncio.to_thread(_show, result, monkeypatch, capsys)

    # The same flow with the switch on differs from it by exactly the one fact line.
    _on(tmp_path, monkeypatch, "artifacts")
    on_seen = []
    on = await asyncio.wait_for(_flow(repo, on_seen).run(), 120)
    assert on.completed
    on_prompt = _check_prompt(on_seen)
    removed = [ln for ln in on_prompt.splitlines() if not ln.startswith(UNCHANGED_LINE)]
    assert len(removed) == len(on_prompt.splitlines()) - 1


async def test_switch_off_a_review_packet_has_no_key(repo, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "artifacts")
    seen = []
    runner = _flow(repo, seen, steps=REVIEW_STEPS, roles=REVIEW_ROLES,
                   launcher=_reviewer([APPROVE]))
    result = await asyncio.wait_for(runner.run(), 180)
    assert result.completed, result.stopped
    packet, = _packets(seen).values()
    assert "patch_change" not in packet
    assert "change" not in _receipts(result)[("build", 1)]
    reviewer_prompt = next(p for s, _, p in seen if s == "review")
    assert "Garuda measured no change" not in reviewer_prompt


# --- planted bug -----------------------------------------------------------------------------

def test_planted_bug_unknown_reported_as_unchanged_is_caught(tmp_path):
    import pytest

    from tests.planted_bugs import Fault, assert_catches

    async def scenario(root):
        work = root / "repo"
        work.mkdir()
        _git(work, "init", "-q")
        (work / "a.txt").write_text("a\n")
        _git(work, "add", ".")
        _git(work, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "b")
        with pytest.MonkeyPatch.context() as mp:
            _on(root, mp, "artifacts")
            mp.setattr("garuda.workspace.evidence.changed_since_baseline", lambda *a, **k: None)
            seen = []
            result = await asyncio.wait_for(_flow(work, seen).run(), 120)
            assert _receipts(result)[("build", 1)]["change"] == "unknown", "unknown became unchanged"
            assert all("no change" not in p for _, _, p in seen)

    def unknown_is_unchanged(mp):
        mp.setattr(patch_change, "classify", lambda changed: "unchanged")
        mp.setattr(patch_change, "measure", lambda *a, **k: "unchanged")

    assert_catches(scenario, Fault("unknown-as-unchanged", unknown_is_unchanged,
                                   "unknown became unchanged"), tmp_path / "planted")


# --- mutations the review found uncaught --------------------------------------------------

def test_the_reviewer_is_told_no_change_only_for_unchanged():
    """M12: ``unknown`` (nothing measured) and ``changed`` never get the "no change" line."""
    from garuda.flows import prompting

    for value, told in (("unchanged", True), ("unknown", False), ("changed", False), (None, False)):
        packet = _packet(**({"patch_change": value} if value else {}))
        prompt = prompting.render_packet(packet)
        assert (patch_change.PACKET_UNCHANGED_LINE in prompt) is told, value
        assert ("measured no change" in prompt) is told, value


async def test_a_stopped_patch_attempt_has_no_change(repo, tmp_path, monkeypatch):
    """M5: only a done attempt is measured."""
    _on(tmp_path, monkeypatch, "artifacts")

    async def no_blocks(launch):
        return StepResult(str(uuid.uuid4()), True, "I did it, no blocks")

    seen = []
    result = await asyncio.wait_for(
        _flow(repo, seen, steps=STEPS[:1], launcher=no_blocks).run(), 120)
    assert result.stopped is not None and result.stopped.code == "flow.output_missing"
    receipt = _receipts(result)[("build", 1)]
    assert receipt["status"] == "stopped" and "change" not in receipt


async def test_a_failed_measure_is_unknown_and_the_attempt_stays_done(repo, tmp_path, monkeypatch):
    """The plain step's measure never loses a done attempt's receipt."""
    _on(tmp_path, monkeypatch, "artifacts")

    def boom(self, step_id, done):
        raise RuntimeError("records unreadable")

    monkeypatch.setattr(FlowRunner, "_first_attempt", boom)
    seen = []
    result = await asyncio.wait_for(_flow(repo, seen, steps=STEPS[:1]).run(), 120)
    assert result.completed, result.stopped
    receipt = _receipts(result)[("build", 1)]
    assert receipt["status"] == "done" and receipt["change"] == "unknown"


async def test_the_fact_names_only_the_attempt_whose_patch_is_read(repo, monkeypatch):
    """M7: the receipt of the attempt the input points at decides, not another attempt's."""
    from types import SimpleNamespace

    runner = _flow(repo, [])
    runner.protections = True
    monkeypatch.setattr(engine, "receipts", lambda *a, **k: [])
    done = [{"step": "build", "attempt": 1, "change": "unchanged"},
            {"step": "build", "attempt": 2, "change": "changed"},
            {"step": "other", "attempt": 2, "change": "unchanged"}]
    ref = SimpleNamespace(producer_step="build", attempt=2)
    assert runner._unchanged_attempt(ref, done) is None
    assert runner._unchanged_attempt(SimpleNamespace(producer_step="build", attempt=1),
                                     done) == 1
    runner.protections = False
    assert runner._unchanged_attempt(SimpleNamespace(producer_step="build", attempt=1),
                                     done) is None


def test_a_delegate_lead_reading_an_unchanged_patch_is_told():
    """M16: the delegate lead's input gets the same fact."""
    from types import SimpleNamespace

    from garuda.flows import prompting

    ref = SimpleNamespace(type="patch", producer_step="build", attempt=1, path="p")
    told = prompting.render_lead_input(ref, "patch text", "m" * 16, unchanged_attempt=1)
    assert told.startswith(patch_change.unchanged_fact("build", 1) + "\n")
    plain = prompting.render_lead_input(ref, "patch text", "m" * 16)
    assert "measured no change" not in plain
    step = {"id": "lead", "role": "coder", "delegate": {}}
    prompt = prompting.assemble_lead(
        task="t", flow="f", step=step, role="coder", inputs=[(ref, "patch text")], turn=1,
        max_turns=2, max_workers=2, attached={"p": prompting.Attached(unchanged_attempt=1)})
    assert prompt.count(patch_change.unchanged_fact("build", 1)) == 1
