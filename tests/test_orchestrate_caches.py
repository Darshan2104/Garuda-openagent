"""Untracked cache folders an agent's commands leave in its copy (#1250).

The loop and its scripted agents are those of ``tests/test_orchestrate_loop.py``.
"""
# ruff: noqa: F811  (the imported fixtures are used by name)

from __future__ import annotations

import os
from pathlib import Path

import pytest

from garuda.flows import combine
from tests.test_flow_delegate import _git
from tests.test_flow_delegate_edit import _files
from tests.test_orchestrate_loop import (  # noqa: F401 - fixtures
    API,
    _receipt,
    _runner,
    _summary,
    _task,
    _tasks,
    _work,
    repo,
    switched_on,
)
from tests.test_orchestrate_resume import _labels, _resume, _s

A2 = ("src/api/a.py", "a = 2\n")


async def _run(repo, agent, task=API):
    script = _s(lead_1=_tasks(task), **{f"r1_{task['id']}": agent}, lead_2=_summary())
    result = await _runner(repo, script).run()
    assert result.completed, result.stopped
    row, = _receipt(result)["rounds"][0]["tasks"]
    return row, result


def _commit(repo, rel, text="tracked\n"):
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text)
    _git(repo, "add", "-Af", rel)
    _git(repo, "-c", "maintenance.auto=false", "-c", "gc.auto=0", "commit", "-qm", "cache")


async def test_untracked_caches_are_neither_counted_nor_applied(repo):
    row, _ = await _run(repo, _work(
        A2, ("__pycache__/calc.pyc", "x"), ("src/web/deep/__pycache__/n/b.pyc", "x"),
        ("src/api/__pycache__/a.pyc", "x"), (".pytest_cache/v/n", "x"),
        (".ruff_cache/.gitignore", "*\n"), (".mypy_cache/3.12/a.json", "{}")))
    assert (row["status"], row["changed"]) == ("done", ["src/api/a.py"]), row
    assert _files(repo)["src/api/a.py"] == "a = 2\n"
    assert not [p for p in repo.rglob("*") if p.name.endswith("_cache") or p.name == "__pycache__"]


async def test_a_task_that_changes_no_file_may_run_the_code(repo):
    row, _ = await _run(repo, _work(("__pycache__/calc.pyc", "x")), _task("look", "coder", []))
    assert (row["status"], row["changed"]) == ("done", [])


async def test_a_cache_the_workspace_already_had_untracked_stays_as_it_was(repo):
    for name in ("a.pyc", "b.pyc", "c.pyc"):
        (repo / "__pycache__").mkdir(exist_ok=True)
        (repo / "__pycache__" / name).write_text("old\n")

    async def agent(launch):
        cache = Path(launch.workspace) / "__pycache__"
        (cache / "a.pyc").write_text("new\n")
        (cache / "b.pyc").unlink()
        (cache / "c.pyc").chmod(0o755)
        return await _work(A2)(launch)

    row, _ = await _run(repo, agent)
    assert (row["status"], row["changed"]) == ("done", ["src/api/a.py"]), row
    assert (repo / "__pycache__/a.pyc").read_text() == "old\n"
    assert (repo / "__pycache__/b.pyc").read_text() == "old\n"


@pytest.mark.parametrize("text", ["changed\n", None], ids=["changed", "deleted"])
async def test_a_tracked_file_in_a_cache_folder_still_counts(repo, text):
    _commit(repo, "__pycache__/kept.txt")
    row, _ = await _run(repo, _work(A2, ("__pycache__/kept.txt", text)))
    assert row["status"] == "failed" and combine.OUT_OF_SCOPE in row["reason"]
    assert "__pycache__/kept.txt" in row["reason"]
    assert _files(repo)["src/api/a.py"] == "a = 1\n"


async def test_a_tracked_cache_file_inside_the_paths_is_applied(repo):
    _commit(repo, "src/api/__pycache__/kept.txt")
    row, _ = await _run(repo, _work(("src/api/__pycache__/kept.txt", "changed\n")))
    assert row["changed"] == ["src/api/__pycache__/kept.txt"]
    assert (repo / "src/api/__pycache__/kept.txt").read_text() == "changed\n"


@pytest.mark.parametrize("path", [
    "__pycache__", "src/web/.ruff_cache", "pycache/a.pyc", "__pycache__x/a.pyc", "a.pyc",
    ".cache/a", ".coverage"])
async def test_any_other_stray_file_still_fails_the_task(repo, path):
    """A file only named like one of the folders included."""
    row, _ = await _run(repo, _work(A2, (path, "x")))
    assert row["status"] == "failed" and combine.OUT_OF_SCOPE in row["reason"], row


@pytest.mark.parametrize("where", ["the folder", "a file in it", "a folder in it"])
async def test_a_symlink_still_fails_the_task(repo, tmp_path, where):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f").write_text("mine\n")

    async def agent(launch):
        cache = Path(launch.workspace) / "__pycache__"
        if where != "the folder":
            cache.mkdir()
            cache = cache / "x"
        os.symlink(outside / "f" if where == "a file in it" else outside, cache)
        return await _work(A2)(launch)

    row, _ = await _run(repo, agent)
    assert row["status"] == "failed", row
    assert (outside / "f").read_text() == "mine\n" and len(list(outside.iterdir())) == 1


@pytest.mark.parametrize("shape", ["file for folder", "folder for file"])
async def test_a_cache_replaced_by_another_kind_of_entry_fails_the_task(repo, shape):
    (repo / "__pycache__").mkdir()
    (repo / "__pycache__/a.pyc").write_text("old\n")

    async def agent(launch):
        root = Path(launch.workspace) / "__pycache__"
        (root / "a.pyc").unlink()
        if shape == "file for folder":
            root.rmdir()
            root.write_text("x")
        else:
            (root / "a.pyc").mkdir()
            (root / "a.pyc/x").write_text("x")
        return await _work(A2)(launch)

    row, _ = await _run(repo, agent)
    assert row["status"] == "failed" and row["reason"].startswith("combine."), row
    assert (repo / "__pycache__/a.pyc").read_text() == "old\n"


async def test_a_resume_reuses_a_task_that_left_caches(repo):
    first = await _runner(repo, _s(
        lead_1=_tasks(API), r1_api=_work(A2, ("__pycache__/a.pyc", "x")),
        lead_2="no blocks", lead_2_retry="still none"), None).run()
    assert not first.completed
    script = _s(lead_2=_summary())
    second = await _resume(repo, first, script)
    assert second.completed, second.stopped
    assert _labels(script) == ["lead-2"]
    assert _files(repo)["src/api/a.py"] == "a = 2\n" and not (repo / "__pycache__").exists()


def test_the_shared_capture_still_counts_a_cache(repo, tmp_path):
    """``combine`` (a ``delegate`` step's edit mode) is unchanged."""
    base = combine.capture_base(repo, tmp_path / "base")
    copy = combine.worker_repository(base, tmp_path / "copy")
    (copy / "__pycache__").mkdir()
    (copy / "__pycache__/a.pyc").write_text("x")
    result = combine.capture_worker(copy, base, task="t")
    assert result.paths == ("__pycache__/a.pyc",)
    with pytest.raises(combine.CombineRefused, match="outside its paths"):
        combine.check_scope(result, ["src"], task="t")
