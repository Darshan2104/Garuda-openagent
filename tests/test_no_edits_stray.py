"""The per-path record of a read-only step's change, and what a resume reads from it (#1217)."""

import os
import stat
import time

from garuda.flows import stray_changes
from garuda.workspace.no_edits import NoEditsGuard, describe, manifest, still_there


def _workspace(tmp_path):
    root = tmp_path / "ws"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "keep.md").write_text("keep\n")
    (root / "a.txt").write_text("a\n")
    (root / "old.txt").write_text("old\n")
    return root


def _by_path(record):
    return {entry["path"]: entry for entry in record["stray"]}


def test_the_record_names_added_removed_and_changed_paths(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    a_mode = stat.S_IMODE((root / "a.txt").stat().st_mode)
    (root / "sneaky.txt").write_text("x")
    (root / "old.txt").unlink()
    (root / "a.txt").write_text("tampered, longer\n")
    record = guard.check().record()

    assert record["result"] == "changed" and record["stray_complete"] is True
    entries = _by_path(record)
    assert [e["path"] for e in record["stray"]] == sorted(entries)
    assert set(entries) == set(record["changed"])
    assert entries["sneaky.txt"]["before"] is None
    assert isinstance(entries["sneaky.txt"]["after"], str)
    assert entries["old.txt"]["before"][0] == stat.S_IFREG and entries["old.txt"]["after"] is None
    assert entries["a.txt"]["before"] == [stat.S_IFREG, a_mode]
    assert isinstance(entries["a.txt"]["after"], str)
    assert record["changed_count"] == len(record["changed"])  # existing keys unchanged


def test_a_directory_changed_only_in_metadata_is_recorded_with_its_mode(tmp_path):
    root = _workspace(tmp_path)
    # File times are coarse (a clock tick of a few ms on Linux): let the tick that
    # created docs/ pass, or adding a file to it would leave its times unchanged.
    time.sleep(0.05)
    guard = NoEditsGuard(root)
    mode = stat.S_IMODE((root / "docs").stat().st_mode)
    (root / "docs" / "sneaky.txt").write_text("x")
    entries = _by_path(guard.check().record())
    assert entries["docs"]["before"] == [stat.S_IFDIR, mode]
    assert isinstance(entries["docs"]["after"], str)
    assert entries["docs/sneaky.txt"]["before"] is None


def test_no_baseline_records_no_paths(tmp_path):
    guard = NoEditsGuard(tmp_path / "missing")
    record = guard.check().record()
    assert record["result"] == "changed"
    assert record["stray"] == [] and record["stray_complete"] is False


def test_an_unchanged_workspace_records_nothing(tmp_path):
    root = _workspace(tmp_path)
    record = NoEditsGuard(root).check().record()
    assert record["result"] == "unchanged" and record["stray"] == []


def test_an_added_file_is_still_there_until_removed(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    (root / "sneaky.txt").write_text("x")
    stray = guard.check().stray
    assert [e["path"] for e in still_there(stray, manifest(root))] == ["sneaky.txt"]
    (root / "sneaky.txt").unlink()
    assert still_there(stray, manifest(root)) == []


def test_a_changed_file_is_still_there_until_rewritten(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    (root / "a.txt").write_text("tampered\n")
    stray = guard.check().stray
    assert [e["path"] for e in still_there(stray, manifest(root))] == ["a.txt"]
    (root / "a.txt").write_text("a\n")
    assert still_there(stray, manifest(root)) == []


def test_a_directory_whose_stray_file_was_deleted_is_not_still_there(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    (root / "docs" / "sneaky.txt").write_text("x")
    stray = guard.check().stray
    assert {e["path"] for e in still_there(stray, manifest(root))} == {"docs/sneaky.txt"}
    (root / "docs" / "sneaky.txt").unlink()
    assert still_there(stray, manifest(root)) == []


def test_a_directory_whose_mode_changed_is_still_there(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    mode = stat.S_IMODE((root / "docs").stat().st_mode)
    os.chmod(root / "docs", mode ^ 0o001)
    try:
        stray = guard.check().stray
        assert [e["path"] for e in still_there(stray, manifest(root))] == ["docs"]
    finally:
        os.chmod(root / "docs", mode)


def test_a_removed_file_is_still_there_until_restored(tmp_path):
    root = _workspace(tmp_path)
    guard = NoEditsGuard(root)
    (root / "old.txt").unlink()
    stray = guard.check().stray
    assert [e["path"] for e in still_there(stray, manifest(root))] == ["old.txt"]
    (root / "old.txt").write_text("old\n")
    assert still_there(stray, manifest(root)) == []


def test_a_malformed_entry_is_treated_as_still_there():
    assert still_there([{"path": "x"}], {}) == [{"path": "x"}]


def test_describe_labels_each_change_and_counts_past_the_limit():
    stray = [{"path": "sneaky.txt", "before": None, "after": "d1"},
             {"path": "docs/x.md", "before": [stat.S_IFREG, 0o644], "after": "d2"},
             {"path": "old.txt", "before": [stat.S_IFREG, 0o644], "after": None}]
    assert describe(stray) == "sneaky.txt (added), docs/x.md (changed), old.txt (removed)"
    assert describe(stray, limit=1) == "sneaky.txt (added) and 2 more"


def test_describe_skips_a_changed_parent_directory_of_a_listed_path():
    stray = [{"path": "docs", "before": [stat.S_IFDIR, 0o755], "after": "d0"},
             {"path": "docs/sneaky.txt", "before": None, "after": "d1"},
             {"path": "lone", "before": [stat.S_IFDIR, 0o755], "after": "d2"}]
    assert describe(stray) == "docs/sneaky.txt (added), lone (changed)"


def _receipt(step, attempt, status, *, stray=True, code="flow.no_edits_changed"):
    receipt = {"step": step, "attempt": attempt, "status": status}
    if status == "stopped":
        receipt["stop"] = {"code": code, "message": "m"}
        receipt["no_edits"] = {"result": "changed", "changed": ["s"], "changed_count": 1,
                               "reason": "", "label": "l"}
        if stray:
            receipt["no_edits"].update(
                stray=[{"path": "s", "before": None, "after": "d"}], stray_complete=True)
    return receipt


def test_pending_reads_only_each_steps_latest_receipt():
    first = _receipt("plan", 1, "stopped")
    second = _receipt("plan", 2, "stopped", code="flow.step_failed")
    assert stray_changes.pending([first]) == [first]
    assert stray_changes.pending([first, second]) == []
    third = _receipt("plan", 3, "stopped")
    assert stray_changes.pending([first, second, third]) == [third]


def test_pending_is_cleared_by_a_later_done_receipt():
    stopped = _receipt("plan", 1, "stopped")
    assert stray_changes.pending([stopped, _receipt("plan", 2, "done")]) == []
    assert stray_changes.pending([stopped, _receipt("build", 1, "done")]) == [stopped]


def test_pending_ignores_a_receipt_written_before_the_record():
    assert stray_changes.pending([_receipt("plan", 1, "stopped", stray=False)]) == []


def test_refusal_names_the_paths_still_there(tmp_path):
    root = _workspace(tmp_path)
    (root / "sneaky.txt").write_text("x")
    stray = [{"path": "sneaky.txt", "before": None, "after": "d"}]
    receipt = _receipt("plan", 1, "stopped")
    receipt["no_edits"]["stray"] = stray
    stop = stray_changes.refusal([receipt], root, "`garuda flow resume F`")
    assert stop.code == "flow.no_edits_changed" and stop.step == "plan"
    assert "step plan (attempt 1)" in str(stop) and "sneaky.txt (added)" in str(stop)
    assert "then `garuda flow resume F`." in str(stop)
    (root / "sneaky.txt").unlink()
    assert stray_changes.refusal([receipt], root, "next") is None


def test_refusal_refuses_when_the_workspace_cannot_be_listed(tmp_path):
    receipt = _receipt("plan", 1, "stopped")
    stop = stray_changes.refusal([receipt], tmp_path / "missing", "next")
    assert stop is not None and stop.code == "flow.no_edits_changed"
    assert "could not be listed" in str(stop)
