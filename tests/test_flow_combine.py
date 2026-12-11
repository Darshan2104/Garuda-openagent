"""The Git layer of parallel editing workers (#1136): scopes, capture, proof, apply.

Real temporary repositories; no harness and no model. A "worker" here is the
test writing files into its detached repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

import pytest

from garuda.flows import combine as cb
from garuda.flows import delegate
from garuda.workspace import snapshot_proto as snap


def _git(repo, *args, input=None):
    return snap.git(repo, *args, input=input).stdout.decode()


def _write(root: Path, rel: str, data: str | bytes) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)


def _state(repo: Path) -> dict:
    """What a combine must never change: HEAD, its ref, the index and every ref."""
    return {
        "head": _git(repo, "rev-parse", "HEAD").strip(),
        "symbolic": snap.git(repo, "symbolic-ref", "-q", "HEAD", check=False).stdout,
        "index": hashlib.sha256(snap.git(repo, "ls-files", "-s", "-z").stdout).hexdigest(),
        "refs": _git(repo, "for-each-ref"),
        "stash": snap.git(repo, "stash", "list", check=False).stdout,
    }


def _files(repo: Path) -> dict[str, bytes]:
    """Every file outside .git, with its bytes (symlinks as their target)."""
    out = {}
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if path.is_symlink():
            out[rel] = b"-> " + os.readlink(path).encode()
        elif path.is_file():
            out[rel] = path.read_bytes()
    return out


@pytest.fixture
def dest(tmp_path) -> Path:
    repo = tmp_path / "dest"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, ".gitignore", "build/\n")
    _write(repo, "src/a.py", "a = 1\n")
    _write(repo, "src/b.py", "b = 1\n")
    _write(repo, "lib/c.txt", "c\n")
    _write(repo, "docs/readme.md", "readme\n")
    _write(repo, "old.txt", "old\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    # Uncommitted, untracked and ignored files: the first two are in the base.
    _write(repo, "docs/readme.md", "readme, edited but not committed\n")
    _write(repo, "notes/todo.txt", "untracked todo\n")
    _write(repo, "build/out.bin", b"\x00ignored")
    return repo


@pytest.fixture
def base(dest, tmp_path) -> cb.Base:
    return cb.capture_base(dest, tmp_path / "flow" / "base")


def _worker(base: cb.Base, tmp_path: Path, name: str) -> Path:
    return cb.worker_repository(base, tmp_path / "flow" / "workers" / name)


def _done(base, repo, task, paths, **kwargs) -> cb.DoneWorker:
    return cb.DoneWorker(task, paths, cb.capture_worker(repo, base, task=task, **kwargs))


def _refused_and_untouched(dest: Path, call, code: str) -> cb.CombineRefused:
    before_state, before_files = _state(dest), _files(dest)
    with pytest.raises(cb.CombineRefused) as caught:
        call()
    assert caught.value.code == code, caught.value
    assert "\n" not in str(caught.value)
    assert _state(dest) == before_state
    assert _files(dest) == before_files
    return caught.value


# --- applying disjoint work ----------------------------------------------------------------


def test_two_workers_combine_into_the_working_tree_only(dest, base, tmp_path):
    before = _state(dest)
    one, two = _worker(base, tmp_path, "one"), _worker(base, tmp_path, "two")
    _write(one, "src/a.py", "a = 2\n")
    _write(one, "src/new.py", "new = True\n")
    (two / "lib" / "c.txt").unlink()
    _write(two, "docs/readme.md", "readme, rewritten by a worker\n")
    workers = [_done(base, one, "one", ["src"]), _done(base, two, "two", ["lib", "docs/"])]

    combination = cb.combine(dest, base, workers)

    assert combination.paths == ("docs/readme.md", "lib/c.txt", "src/a.py", "src/new.py")
    assert combination.workers == (("one", ("src/a.py", "src/new.py")),
                                   ("two", ("docs/readme.md", "lib/c.txt")))
    assert (dest / "src/a.py").read_text() == "a = 2\n"
    assert (dest / "src/new.py").read_text() == "new = True\n"
    assert not (dest / "lib/c.txt").exists()
    assert (dest / "docs/readme.md").read_text() == "readme, rewritten by a worker\n"
    # Untouched base files, the untracked file and the ignored file are as they were.
    assert (dest / "src/b.py").read_text() == "b = 1\n"
    assert (dest / "notes/todo.txt").read_text() == "untracked todo\n"
    assert (dest / "build/out.bin").read_bytes() == b"\x00ignored"
    # No commit, branch, ref, stash or index change: the work is unstaged.
    assert _state(dest) == before
    status = _git(dest, "status", "--porcelain=v1", "--untracked-files=all")
    assert " M src/a.py" in status and " D lib/c.txt" in status and "?? src/new.py" in status
    assert snap.capture(dest).tree == combination.tree


def test_three_workers_with_a_notes_only_worker_and_a_binary_file(dest, base, tmp_path):
    before = _state(dest)
    one, two, notes = (_worker(base, tmp_path, n) for n in ("one", "two", "notes"))
    blob = bytes(range(256)) * 64
    _write(one, "src/img.bin", blob)
    _write(two, "lib/c.txt", "c, changed\n")
    workers = [_done(base, one, "one", ["src"]), _done(base, two, "two", ["lib"]),
               _done(base, notes, "notes", [])]
    assert workers[2].result.patch == b"" and workers[2].result.paths == ()
    assert workers[2].result.tree == base.tree

    cb.combine(dest, base, workers)

    assert (dest / "src/img.bin").read_bytes() == blob
    assert (dest / "lib/c.txt").read_text() == "c, changed\n"
    assert _state(dest) == before


def test_uncommitted_and_untracked_files_are_in_the_base_and_preserved(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    # The worker's copy holds the destination as it was, not as committed.
    assert (worker / "docs/readme.md").read_text() == "readme, edited but not committed\n"
    assert (worker / "notes/todo.txt").read_text() == "untracked todo\n"
    assert not (worker / "build").exists()
    _write(worker, "notes/todo.txt", "untracked todo, done\n")
    cb.combine(dest, base, [_done(base, worker, "w", ["notes"])])
    assert (dest / "notes/todo.txt").read_text() == "untracked todo, done\n"
    assert (dest / "docs/readme.md").read_text() == "readme, edited but not committed\n"
    assert "?? notes/todo.txt" in _git(dest, "status", "--porcelain=v1", "--untracked-files=all")


def test_a_worker_repository_is_a_detached_copy_with_no_link_back(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    git_dir = worker / ".git"
    assert not (git_dir / "objects" / "info" / "alternates").exists()
    assert _git(worker, "rev-parse", "refs/garuda/snapshot").strip() == base.snapshot.commit
    assert _git(worker, "remote").strip() == ""
    assert snap.capture(worker).tree == base.tree
    # The worker's objects are its own: deleting the base repository leaves them readable.
    shutil.rmtree(base.repo)
    assert _git(worker, "cat-file", "-t", base.tree).strip() == "tree"


# --- task scopes ---------------------------------------------------------------------------


@pytest.mark.parametrize("first,second", [
    ("src", "src"), ("src", "src/a.py"), ("src/a.py", "src"), ("Src/a", "src/A/b"),
    ("docs/", "DOCS"),
])
def test_overlapping_task_scopes_are_refused(dest, base, tmp_path, first, second):
    tasks = [{"id": "one", "paths": ["lib", first]}, {"id": "two", "paths": [second]}]
    with pytest.raises(cb.CombineRefused) as caught:
        cb.check_task_scopes(tasks)
    assert caught.value.code == cb.SCOPES_OVERLAP
    assert cb.scope_overlap(tasks)
    # Before any proof or apply: even workers that changed nothing are refused.
    one, two = _worker(base, tmp_path, "one"), _worker(base, tmp_path, "two")
    workers = [_done(base, one, "one", ["lib", first]), _done(base, two, "two", [second])]
    _refused_and_untouched(dest, lambda: cb.combine(dest, base, workers), cb.SCOPES_OVERLAP)


def test_sibling_prefixes_do_not_overlap():
    assert cb.scope_overlap([{"id": "a", "paths": ["src/a"]}, {"id": "b", "paths": ["src/ab"]},
                             {"id": "c", "paths": []}]) is None


@pytest.mark.parametrize("paths", [
    ["../x"], ["/etc"], [".git/config"], ["src/.GIT/x"], ["a/./b"], ["a//b"], [""], ["/"],
    ["src\\a"], ["a\nb"], [7], "src", None, [f"p{i}" for i in range(17)], ["x" * 300],
])
def test_invalid_task_paths_are_refused(paths):
    value, why = cb.read_paths(paths)
    assert value is None and why
    with pytest.raises(cb.CombineRefused) as caught:
        cb.validate_paths(paths, task="t")
    assert caught.value.code == cb.PATHS_INVALID and "\n" not in str(caught.value)


def test_valid_task_paths_drop_a_trailing_slash():
    assert cb.read_paths(["src/", "docs/a.md", ".github/workflows"]) == (
        ["src", "docs/a.md", ".github/workflows"], None)
    assert cb.read_paths([]) == ([], None)
    assert cb.read_paths([f"p{i}" for i in range(16)])[1] is None


def _edit_task(task_id, paths):
    return {"id": task_id, "objective": f"do {task_id}", "output_format": "notes",
            "paths": paths, "boundaries": "only the listed paths"}


def test_validate_tasks_reads_paths_with_the_edit_schema():
    block = json.dumps([_edit_task("a", ["src/"]), _edit_task("b", [])])
    tasks, why = delegate.validate_tasks(block, 3, cb.EDIT_TASKS)
    assert why is None
    assert [t["paths"] for t in tasks] == [["src"], []]
    # A stored list reads back the same (how a resumed attempt reuses it).
    assert delegate.validate_tasks(json.dumps(tasks), 3, cb.EDIT_TASKS) == (tasks, None)
    overlap = json.dumps([_edit_task("a", ["src"]), _edit_task("b", ["SRC/x"])])
    assert "overlaps task a" in delegate.validate_tasks(overlap, 3, cb.EDIT_TASKS)[1]
    bad = json.dumps([_edit_task("a", ["../up"])])
    assert delegate.validate_tasks(bad, 3, cb.EDIT_TASKS)[1].startswith("task 1 has the paths entry")
    research = json.dumps([_edit_task("a", ["src"])])  # the research mode wants sources
    assert "exactly the keys id, objective, output_format, sources" in \
        delegate.validate_tasks(research, 3)[1]


def test_a_schema_reader_that_raises_is_an_invalid_block():
    def broken(_value):
        raise RuntimeError("reader bug")

    schema = delegate.TaskSchema(cb.EDIT_TASK_FIELDS, readers={"paths": broken})
    tasks, why = delegate.validate_tasks(json.dumps([_edit_task("a", [])]), 3, schema)
    assert tasks is None and why == "task 1 has a paths that cannot be read"


# --- refused workers -----------------------------------------------------------------------


def test_a_worker_outside_its_scope_is_refused_and_nothing_is_applied(dest, base, tmp_path):
    good, bad = _worker(base, tmp_path, "good"), _worker(base, tmp_path, "bad")
    _write(good, "src/a.py", "a = 3\n")
    _write(bad, "lib/c.txt", "in scope\n")
    _write(bad, "old.txt", "outside its scope\n")
    workers = [_done(base, good, "good", ["src"]), _done(base, bad, "bad", ["lib"])]
    refused = _refused_and_untouched(dest, lambda: cb.combine(dest, base, workers), cb.OUT_OF_SCOPE)
    assert refused.task == "bad" and '"old.txt"' in refused.message
    with pytest.raises(cb.CombineRefused):
        cb.check_scope(workers[1].result, ["lib"], task="bad")
    # A notes-only task (no paths) may change nothing at all.
    with pytest.raises(cb.CombineRefused) as caught:
        cb.check_scope(workers[0].result, [], task="good")
    assert caught.value.code == cb.OUT_OF_SCOPE


def test_scope_containment_is_case_folded(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    _write(worker, "Lib/new.txt", "new\n")
    result = cb.capture_worker(worker, base)
    assert cb.check_scope(result, ["lib"]) == ("lib",)


@pytest.mark.parametrize("name", [".gitignore", "src/.gitignore", ".gitattributes",
                                  "src/.GitAttributes"])
def test_a_worker_that_changed_git_metadata_is_refused(dest, base, tmp_path, name):
    good, bad = _worker(base, tmp_path, "good"), _worker(base, tmp_path, "bad")
    _write(good, "lib/c.txt", "fine\n")
    _write(bad, name, "*.py\n")
    scope = name.rsplit("/", 1)[0] if "/" in name else name
    workers = [_done(base, good, "good", ["lib"]), _done(base, bad, "bad", [scope])]
    _refused_and_untouched(dest, lambda: cb.combine(dest, base, workers), cb.METADATA_PATH)


def test_a_worker_that_added_gitmodules_cannot_be_captured(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    _write(worker, ".gitmodules", '[submodule "x"]\n\tpath = x\n')
    with pytest.raises(cb.CombineRefused) as caught:
        cb.capture_worker(worker, base, task="w")
    assert caught.value.code == cb.WORKER_UNREADABLE and "snapshot.submodules" in caught.value.message


def test_a_worker_that_added_a_symlink_is_refused(dest, base, tmp_path):
    good, bad = _worker(base, tmp_path, "good"), _worker(base, tmp_path, "bad")
    _write(good, "lib/c.txt", "fine\n")
    (bad / "src" / "link.py").symlink_to("a.py")
    workers = [_done(base, good, "good", ["lib"]), _done(base, bad, "bad", ["src"])]
    assert workers[1].result.links == ("src/link.py",)
    _refused_and_untouched(dest, lambda: cb.combine(dest, base, workers), cb.LINK_ENTRY)


def test_a_result_for_another_base_is_refused(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    _write(worker, "src/a.py", "a = 4\n")
    result = cb.capture_worker(worker, base)
    _write(dest, "lib/c.txt", "the user edited this\n")
    other = cb.capture_base(dest, tmp_path / "flow" / "base2")
    _refused_and_untouched(
        dest, lambda: cb.combine(dest, other, [cb.DoneWorker("w", ["src"], result)]),
        cb.FOREIGN_RESULT)


def test_a_patch_that_does_not_match_its_tree_fails_the_proof(dest, base, tmp_path):
    one, two = _worker(base, tmp_path, "one"), _worker(base, tmp_path, "two")
    _write(one, "src/a.py", "a = 5\n")
    _write(two, "src/a.py", "a = 6\n")
    first, second = cb.capture_worker(one, base), cb.capture_worker(two, base)
    forged = cb.WorkerResult(first.base_tree, first.tree, second.patch, first.paths)
    refused = _refused_and_untouched(
        dest, lambda: cb.combine(dest, base, [cb.DoneWorker("one", ["src"], forged)]), cb.CONFLICT)
    assert refused.reason == "tree_mismatch"


# --- a stale base --------------------------------------------------------------------------


def _edit_file(dest):
    _write(dest, "old.txt", "the user changed this\n")


def _stage(dest):
    _git(dest, "add", "docs/readme.md")


def _commit(dest):
    _git(dest, "commit", "-q", "--allow-empty", "-m", "more")


def _switch(dest):
    _git(dest, "branch", "other")
    _git(dest, "symbolic-ref", "HEAD", "refs/heads/other")


@pytest.mark.parametrize("change", [_edit_file, _stage, _commit, _switch])
def test_a_destination_changed_since_the_base_is_refused(dest, base, tmp_path, change):
    worker = _worker(base, tmp_path, "w")
    _write(worker, "src/a.py", "a = 7\n")
    workers = [_done(base, worker, "w", ["src"])]
    change(dest)
    combination = cb.prove_combination(base, workers)  # the proof does not read the destination
    _refused_and_untouched(dest, lambda: cb.apply_combination(dest, base, combination),
                           cb.STALE_BASE)
    assert (dest / "src/a.py").read_text() == "a = 1\n"


def test_applying_the_same_combination_twice_is_refused(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    _write(worker, "src/a.py", "a = 8\n")
    combination = cb.combine(dest, base, [_done(base, worker, "w", ["src"])])
    assert (dest / "src/a.py").read_text() == "a = 8\n"
    _refused_and_untouched(dest, lambda: cb.apply_combination(dest, base, combination),
                           cb.STALE_BASE)


def test_a_destination_the_snapshot_refuses_has_a_typed_refusal(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(cb.CombineRefused) as caught:
        cb.capture_base(plain, tmp_path / "base")
    assert caught.value.code == cb.BASE_UNSUPPORTED


# --- hostile worker repositories ----------------------------------------------------------


def _commits(worker):
    _write(worker, "src/a.py", "a = 9\n")
    _git(worker, "add", "-A")
    _git(worker, "commit", "-q", "-m", "worker commit")
    _write(worker, "src/b.py", "b = 9\n")
    _git(worker, "commit", "-q", "-am", "another")


def _detached_head(worker):
    _commits(worker)
    _git(worker, "checkout", "-q", "--detach", "HEAD~1")
    _write(worker, "src/a.py", "a = 9\n")
    _write(worker, "src/b.py", "b = 9\n")


def _odd_config(worker):
    _git(worker, "config", "diff.noprefix", "true")
    _git(worker, "config", "diff.external", "false")
    _write(worker, "src/a.py", "a = 9\n")
    _write(worker, "src/b.py", "b = 9\n")


@pytest.mark.parametrize("act", [_commits, _detached_head, _odd_config])
def test_a_worker_that_committed_or_moved_head_is_captured_from_its_files(
        dest, base, tmp_path, act):
    worker = _worker(base, tmp_path, "w")
    act(worker)
    cb.combine(dest, base, [_done(base, worker, "w", ["src"])])
    assert (dest / "src/a.py").read_text() == "a = 9\n"
    assert (dest / "src/b.py").read_text() == "b = 9\n"
    assert _git(dest, "log", "--format=%s").splitlines() == ["init"]


def _no_git(worker):
    shutil.rmtree(worker / ".git")


def _git_file(worker):
    shutil.rmtree(worker / ".git")
    (worker / ".git").write_text(f"gitdir: {worker.parent}\n")


def _broken_index(worker):
    (worker / ".git" / "index").write_bytes(b"DIRC garbage")


def _bad_name(worker):
    try:
        (worker / "src" / os.fsdecode(b"bad-\xff.py")).write_text("x\n")
    except OSError:  # macOS (APFS) refuses a name that is not UTF-8
        pytest.skip("this file system refuses a file name that is not UTF-8")


def _huge(worker):
    _write(worker, "src/huge.bin", b"\0" * 4096)


def _filter(worker):
    _write(worker, "src/.gitattributes", "*.py filter=evil\n")


def _fifo(worker):
    os.mkfifo(worker / "src" / "pipe")


def test_a_special_file_a_worker_left_is_not_part_of_its_result(dest, base, tmp_path):
    worker = _worker(base, tmp_path, "w")
    _fifo(worker)  # Git lists no FIFO, so the capture never reads it
    result = cb.capture_worker(worker, base)
    assert result.paths == () and result.tree == base.tree


def _gone(worker):
    shutil.rmtree(worker)


@pytest.mark.parametrize("act", [_no_git, _git_file, _broken_index, _bad_name, _huge, _filter,
                                 _gone])
def test_a_hostile_worker_repository_is_a_typed_refusal(dest, base, tmp_path, act):
    worker = _worker(base, tmp_path, "w")
    act(worker)
    before_state, before_files = _state(dest), _files(dest)
    with pytest.raises(cb.CombineRefused) as caught:
        cb.capture_worker(worker, base, task="w",
                          limits=snap.Limits(max_file_bytes=1024))
    assert caught.value.code == cb.WORKER_UNREADABLE and caught.value.task == "w"
    assert "\n" not in str(caught.value)
    assert _state(dest) == before_state and _files(dest) == before_files
