"""Session worktrees and safe integration on real repositories (#157, plan B.5)."""

import asyncio
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from garuda.core.events import EventStore
from garuda.core.loop import DefaultAgent
from garuda.core.permissions import PermissionEngine
from garuda.core.sessions import SessionStore
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import tools_for_names
from garuda.types import AgentConfig, ToolCall
from garuda.workspace import snapshot_proto as snap
from garuda.workspace import worktrees as wt
from garuda.workspace.lease import LeaseStore
from garuda.workspace.worktrees import WorktreeError
from tests import fake_docker
from tests.planted_bugs import Fault, assert_catches

IMAGE = "python:3.12-slim"


def sh(repo: Path, *args: str) -> str:
    env = {**os.environ, **snap.IDENTITY, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(tmp_path / "home" / "settings.yaml"))
    monkeypatch.setenv("GARUDA_LEASES_DIR", str(tmp_path / "leases"))
    monkeypatch.setenv("GARUDA_SESSIONS_DIR", str(tmp_path / "sessions"))


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    sh(path, "init", "-q", "-b", "main")
    (path / "app.txt").write_text("one\n")
    sh(path, "add", ".")
    sh(path, "commit", "-qm", "base")
    return path


def _checkout_state(repo: Path) -> tuple:
    return (
        sh(repo, "rev-parse", "HEAD"),
        sh(repo, "symbolic-ref", "HEAD"),
        hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest(),
        sh(repo, "status", "--porcelain=v1", "--ignored"),
        sh(repo, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads"),
    )


def _passing(directory, command, image, timeout, session_id=None):
    return {"command": command, "exit_code": 0, "passed": True}


# --- isolation --------------------------------------------------------------


def test_shared_is_the_workspace_itself(repo):
    plan = wt.prepare_workspace(repo, "s1", "shared")
    assert (plan.isolation, plan.path) == ("shared", str(repo.resolve()))
    assert sh(repo, "branch", "--list", "garuda/*") == ""


def test_a_worktree_gets_its_own_branch_and_does_not_inherit_uncommitted_edits(repo):
    (repo / "app.txt").write_text("uncommitted\n")
    (repo / "scratch.txt").write_text("untracked\n")

    plan = wt.prepare_workspace(repo, "s1", "worktree")

    path = Path(plan.path)
    assert plan.isolation == "worktree" and plan.branch == "garuda/s1"
    assert path.is_relative_to(wt.worktrees_root())
    assert sh(path, "symbolic-ref", "--short", "HEAD") == "garuda/s1"
    assert (path / "app.txt").read_text() == "one\n" and not (path / "scratch.txt").exists()
    assert plan.dirty_source and plan.dirty_fingerprint
    assert plan.source_head == sh(repo, "rev-parse", "HEAD")
    assert (repo / "app.txt").read_text() == "uncommitted\n"  # source untouched


def test_worktree_store_is_private_under_umask_002(repo):
    previous = os.umask(0o002)
    try:
        plan = wt.prepare_workspace(repo, "s1", "worktree")
    finally:
        os.umask(previous)
    root = wt.worktrees_root()
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    assert stat.S_IMODE(Path(plan.path).parent.stat().st_mode) == 0o700
    assert Path(plan.path).is_dir()


def test_the_session_branch_has_one_owner(repo):
    wt.prepare_workspace(repo, "s1", "worktree")
    with pytest.raises(WorktreeError) as caught:
        wt.prepare_workspace(repo, "s1", "worktree")
    assert caught.value.code == "worktree.branch_taken"


def test_auto_stays_in_place_until_someone_else_is_editing(repo):
    assert wt.prepare_workspace(repo, "s1", "auto").isolation == "shared"
    LeaseStore().acquire(repo, "other", "mutating")
    assert wt.prepare_workspace(repo, "s2", "auto").isolation == "worktree"


@pytest.mark.parametrize("mode", ["worktree", "auto"])
def test_refusals(tmp_path, repo, mode):
    empty = tmp_path / "empty"
    empty.mkdir()
    sh(empty, "init", "-q")
    with pytest.raises(WorktreeError) as caught:
        wt.prepare_workspace(empty, "s1", "worktree")
    assert caught.value.code == "worktree.no_commit"
    with pytest.raises(WorktreeError):
        wt.prepare_workspace(repo, "s1", "elsewhere")


def test_discarding_an_unused_worktree_removes_branch_and_directory(repo):
    plan = wt.prepare_workspace(repo, "s1", "worktree").meta()
    wt.discard_worktree(plan)
    assert not Path(plan["worktree"]).exists()
    assert sh(repo, "branch", "--list", "garuda/*") == ""


# --- integration -------------------------------------------------------------


def _session(repo, session_id="s1"):
    plan = wt.prepare_workspace(repo, session_id, "worktree")
    return {**plan.meta(), "session_id": session_id}, Path(plan.path)


def test_merge_publishes_only_the_integration_ref(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "app.txt").write_text("two\n")  # uncommitted in the worktree
    (tree / "new.txt").write_text("new\n")
    (repo / "other.txt").write_text("landed on main meanwhile\n")
    sh(repo, "add", "other.txt")
    sh(repo, "commit", "-qm", "main moves")
    before = _checkout_state(repo)
    monkeypatch.setattr(wt, "_run_check", _passing)

    result = wt.merge_session(meta, checks=["true"], image=IMAGE)

    assert _checkout_state(repo) == before
    assert sh(repo, "rev-parse", "refs/garuda/integration/s1") == result.commit
    assert result.apply_command == f"git -C {repo.resolve()} merge --ff-only {result.commit}"
    assert sh(repo, "show", f"{result.commit}:app.txt") == "two"
    assert sh(repo, "show", f"{result.commit}:other.txt") == "landed on main meanwhile"
    sh(repo, "merge", "-q", "--ff-only", result.commit)  # the printed command applies cleanly
    assert (repo / "new.txt").read_text() == "new\n"


def test_merge_refuses_without_a_check_or_without_docker(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "app.txt").write_text("two\n")
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=[], image=IMAGE)
    assert caught.value.code == "integration.no_trusted_check"

    monkeypatch.setattr(wt.shutil, "which", lambda _name: None)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    assert caught.value.code == "integration.no_confined_checker"
    assert sh(repo, "for-each-ref", "refs/garuda") == ""


def test_merge_refuses_conflicts_failed_checks_and_tree_changes(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "app.txt").write_text("session\n")
    (repo / "app.txt").write_text("main\n")
    sh(repo, "commit", "-qam", "conflict")
    monkeypatch.setattr(wt, "_run_check", _passing)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    assert caught.value.code == "integration.conflicts"

    meta, tree = _session(repo, "s2")
    (tree / "b.txt").write_text("b\n")
    monkeypatch.setattr(wt, "_run_check", lambda *a: {"command": "x", "passed": False})
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["false"], image=IMAGE)
    assert caught.value.code == "integration.check_failed"

    def tamper(directory, command, image, timeout, session_id=None):
        (directory / "planted.txt").write_text("x")
        return _passing(directory, command, image, timeout)

    monkeypatch.setattr(wt, "_run_check", tamper)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    assert caught.value.code == "integration.check_changed_tree"
    assert sh(repo, "for-each-ref", "refs/garuda") == ""


def test_a_second_publication_for_the_session_is_refused(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    monkeypatch.setattr(wt, "_run_check", _passing)
    wt.merge_session(meta, checks=["true"], image=IMAGE)
    (tree / "c.txt").write_text("c\n")
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    assert caught.value.code == "integration.ref_moved"
    assert "was already merged" in str(caught.value) and "changed since" in str(caught.value)


def test_a_second_merge_of_an_unchanged_session_says_it_was_already_merged(repo, monkeypatch):
    """Merging an already-merged session again said only `integration.ref_moved` (twice);
    it now says the session was already merged, names the commit, and runs no check."""
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    ran = []
    monkeypatch.setattr(wt, "_run_check", lambda *a: ran.append(a[1]) or _passing(*a))
    first = wt.merge_session(meta, checks=["true"], image=IMAGE)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    message = str(caught.value)
    assert caught.value.code == "integration.already_merged"
    assert message.startswith("integration.already_merged: session s1 was already merged")
    assert message.count("integration.already_merged") == 1
    assert f"merge --ff-only {first.commit}" in message
    assert ran == ["true"]
    assert sh(repo, "rev-parse", "refs/garuda/integration/s1") == first.commit


def test_doctor_reports_only_worktrees_holding_unpublished_work(repo, monkeypatch):
    """`garuda doctor` listed every session worktree as unpublished, merged or untouched,
    with a merge hint missing the required `--check`."""
    import json

    from garuda.interfaces.onboarding import _state_diagnostics

    store = SessionStore()

    def recorded(session_id):
        meta, tree = _session(repo, session_id)
        store.session_dir(session_id).mkdir(parents=True, exist_ok=True)
        (store.session_dir(session_id) / "meta.json").write_text(json.dumps(meta))
        return meta, tree

    recorded("untouched")
    merged, merged_tree = recorded("merged")
    (merged_tree / "b.txt").write_text("b\n")
    monkeypatch.setattr(wt, "_run_check", _passing)
    wt.merge_session(merged, checks=["true"], image=IMAGE)
    _pending, pending_tree = recorded("pending")
    (pending_tree / "c.txt").write_text("c\n")
    _after, after_tree = recorded("after")  # merged, then changed again
    (after_tree / "d.txt").write_text("d\n")
    wt.merge_session(_after, checks=["true"], image=IMAGE)
    (after_tree / "d.txt").write_text("changed\n")
    _committed, committed_tree = recorded("commit")  # committed in the worktree, clean
    (committed_tree / "e.txt").write_text("e\n")
    sh(committed_tree, "add", "e.txt")
    sh(committed_tree, "commit", "-qm", "work")

    found = {Path(d.message.removeprefix("worktree ")).name: d
             for d in _state_diagnostics() if d.code == "worktree.unpublished"}
    assert sorted(found) == ["after", "commit", "pending"]
    fix = found["pending"].fix
    assert "`garuda sessions merge pending --check COMMAND`" in fix
    assert "`garuda sessions remove-worktree pending --force`" in fix


def test_removal_refuses_unpublished_work(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    with pytest.raises(WorktreeError) as caught:
        wt.remove_worktree(meta)
    assert caught.value.code == "worktree.unmerged" and tree.exists()

    monkeypatch.setattr(wt, "_run_check", _passing)
    wt.merge_session(meta, checks=["true"], image=IMAGE)
    (tree / "c.txt").write_text("after publication\n")
    with pytest.raises(WorktreeError):
        wt.remove_worktree(meta)
    (tree / "c.txt").unlink()
    wt.remove_worktree(meta)  # exactly what was published
    assert not tree.exists()


def _docker_image_present() -> bool:
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "run", "--rm", "--pull", "never", "--network", "none", IMAGE, "true"],
        capture_output=True,
    )
    return probe.returncode == 0


@pytest.mark.skipif(not _docker_image_present(), reason=f"needs Docker with {IMAGE} pulled")
def test_checks_really_run_in_docker_against_the_merged_tree(repo):
    meta, tree = _session(repo)
    (tree / "app.txt").write_text("two\n")
    result = wt.merge_session(meta, checks=["grep -q two app.txt"], image=IMAGE)
    assert result.checks[0]["passed"]
    meta, tree = _session(repo, "s2")
    (tree / "b.txt").write_text("b\n")
    with pytest.raises(WorktreeError) as caught:  # the tree is mounted read-only
        wt.merge_session(meta, checks=["touch /src/x"], image=IMAGE)
    assert caught.value.code == "integration.check_failed"
    assert sh(repo, "for-each-ref", "--format=%(refname)", "refs/garuda") == (
        "refs/garuda/integration/s1"
    )


# --- through the runner --------------------------------------------------------


async def _run(workspace, session_id, *, isolation, resume=None):
    from garuda.interfaces.runner import run_agent_task

    model = ScriptModel([
        ModelResponse(content=None, tool_calls=[ToolCall(
            id="1", name="bash", arguments={"command": f"echo {session_id} > made.txt"})]),
        ModelResponse(content=None, tool_calls=[ToolCall(
            id="2", name="task_complete", arguments={"summary": "ok"})]),
    ])
    return await run_agent_task(
        task="do the work",
        model=model,
        agent=DefaultAgent(),
        tools=tools_for_names(["bash", "task_complete"]),
        config=AgentConfig(max_turns=5, enable_verifier=False, permission_mode="yolo"),
        permissions=PermissionEngine(mode="yolo"),
        workspace=str(workspace),
        events=EventStore(session_id=session_id),
        isolation=isolation,
        resume=resume,
    )


async def test_a_worktree_run_edits_and_is_attributed_in_its_worktree(repo):
    result = await _run(repo, "wtrun", isolation="worktree")

    assert result.success, result.final_message
    meta = SessionStore().load_meta("wtrun")
    tree = Path(meta["worktree"])
    assert meta["isolation"] == "worktree" and meta["branch"] == "garuda/wtrun"
    assert (tree / "made.txt").read_text() == "wtrun\n"
    assert not (repo / "made.txt").exists()
    assert result.metadata["workspace_delta"]["changed"] == ["made.txt"]
    assert LeaseStore().holders_of(tree) == []  # released


async def test_a_refused_launch_leaves_no_worktree_behind(repo, monkeypatch):
    from garuda.interfaces.run_guard import WorkspaceLeaseGuard
    from garuda.runtime.capacity import CapacityUnavailable

    def full(self):
        raise CapacityUnavailable("native is at capacity")

    monkeypatch.setattr(WorkspaceLeaseGuard, "acquire", full)
    with pytest.raises(CapacityUnavailable):
        await _run(repo, "refused", isolation="worktree")
    assert sh(repo, "worktree", "list", "--porcelain").count("worktree ") == 1
    assert sh(repo, "branch", "--list", "garuda/*") == ""


async def test_a_resumed_worktree_session_returns_to_its_worktree(repo):
    await _run(repo, "first", isolation="worktree")
    tree = Path(SessionStore().load_meta("first")["worktree"])
    result = await _run(repo, "second", isolation="shared", resume="first")

    assert result.success, result.final_message
    assert SessionStore().load_meta("second")["worktree"] == str(tree)
    assert (tree / "made.txt").read_text() == "second\n"
    assert not (repo / "made.txt").exists()
    with pytest.raises(WorktreeError):
        await _run(repo, "third", isolation="worktree", resume="first")


async def test_the_cli_refuses_a_merge_without_a_check(repo, capsys):
    from garuda.interfaces.main import build_parser, run_sessions

    await _run(repo, "clirun", isolation="worktree")
    parse = build_parser().parse_args
    assert run_sessions(parse(["sessions", "merge", "clirun", "--workspace", str(repo)])) == 2
    assert "integration.no_trusted_check" in capsys.readouterr().err
    remove = parse(["sessions", "remove-worktree", "clirun", "--workspace", str(repo)])
    assert run_sessions(remove) == 2  # unpublished
    assert Path(SessionStore().load_meta("clirun")["worktree"]).exists()


@pytest.mark.parametrize("into", ["--oops", "no-such-branch", "bad..name"])
def test_merge_needs_an_existing_destination_branch(repo, monkeypatch, into):
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    monkeypatch.setattr(wt, "_run_check", _passing)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE, destination=into)
    assert caught.value.code == "integration.no_destination"


def test_a_detached_head_needs_an_explicit_destination(repo, monkeypatch):
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    sh(repo, "checkout", "-q", "--detach")
    monkeypatch.setattr(wt, "_run_check", _passing)
    with pytest.raises(WorktreeError) as caught:
        wt.merge_session(meta, checks=["true"], image=IMAGE)
    assert caught.value.code == "integration.no_destination"
    assert wt.merge_session(meta, checks=["true"], image=IMAGE, destination="main").destination == "main"


@pytest.mark.parametrize("side", ["candidate", "parent"])
@pytest.mark.parametrize("entry_mode,entry_name,reason", [
    ("120000", "link", "link_entry"),
    ("160000", "module", "link_entry"),
    ("100644", ".gitmodules", "metadata_path"),
])
def test_rebase_rejects_link_entries_and_module_metadata(repo, side, entry_mode, entry_name, reason):
    # The snapshot owner refuses submodules before integrate can reach the
    # rebase helper. Exercise the helper's independent tree-entry contract with
    # real Git objects, without weakening snapshot admission or mocking proofs.
    base = snap.capture(repo).tree
    entries = snap.git(repo, "ls-tree", base).stdout
    blob = snap.git(repo, "hash-object", "-w", "--stdin", input=b"new\n").stdout.strip()
    oid = snap.git(repo, "rev-parse", "HEAD").stdout.strip() if entry_mode == "160000" else blob
    kind = "commit" if entry_mode == "160000" else "blob"
    special = snap.git(repo, "mktree", input=entries +
                       f"{entry_mode} {kind} ".encode() + oid + b"\t" + entry_name.encode() + b"\n").stdout.decode().strip()
    regular = snap.git(repo, "mktree", input=entries + b"100644 blob " + blob + b"\tother.txt\n").stdout.decode().strip()
    candidate, onto = (special, regular) if side == "candidate" else (regular, special)
    patch = snap.git(repo, "diff", "--binary", "--full-index", base, candidate).stdout
    before = _checkout_state(repo)
    with pytest.raises(WorktreeError) as caught:
        wt.rebase_snapshot_patch(repo, patch, worker_repo=repo, base_tree=base,
                                 candidate_tree=candidate, onto_tree=onto)
    assert caught.value.code == "integration.stale_base"
    assert caught.value.reason == reason
    assert _checkout_state(repo) == before


@pytest.mark.parametrize("reason", ["unreadable", "apply_failed", "tree_mismatch"])
def test_rebase_refuses_unreadable_trees_and_unproved_patches(repo, reason):
    # Service admission binds the patch and trees, so corrupt combinations are
    # exercised at the helper boundary with real Git, rather than mocked proof.
    base = snap.capture(repo).tree
    (repo / "app.txt").write_text("candidate\n")
    candidate = snap.capture(repo).tree
    patch = snap.git(repo, "diff", "--binary", "--full-index", base, candidate).stdout
    if reason == "tree_mismatch":
        (repo / "app.txt").write_text("wrong patch content\n")
        wrong_tree = snap.capture(repo).tree
        # The path set is correct, but the bytes disagree with candidate.
        patch = snap.git(repo, "diff", "--binary", "--full-index", base, wrong_tree).stdout
    (repo / "app.txt").write_text("one\n")
    (repo / "other.txt").write_text("parent drift\n")
    onto = snap.capture(repo).tree
    if reason == "unreadable":
        base = snap.ZERO_OID  # Valid oid syntax, absent from the worker ODB.
    elif reason == "apply_failed":
        patch = b"not a Git patch\n"
    # Prime Git's stat cache before recording byte-for-byte index evidence;
    # _checkout_state itself calls status, which may refresh that cache.
    sh(repo, "status", "--porcelain=v1", "--ignored")
    before = _checkout_state(repo)
    with pytest.raises(wt.RebaseRefused) as caught:
        wt.rebase_snapshot_patch(repo, patch, worker_repo=repo, base_tree=base,
                                 candidate_tree=candidate, onto_tree=onto)
    assert caught.value.code == "integration.stale_base"
    assert caught.value.reason == reason
    assert snap.capture(repo).tree == onto
    assert _checkout_state(repo) == before


@pytest.mark.parametrize("parent_dir,worker_dir,existing", [
    ("caf\u00e9", "cafe\u0301", False), ("D", "d", True),
])
def test_rebase_rejects_directory_aliases_including_unchanged_paths(repo, parent_dir, worker_dir, existing):
    # macOS Git can precompose paths or reuse an existing directory's spelling
    # during snapshotting. Build distinct spellings in real trees so the helper
    # contract is exercised on every filesystem, including that dev host.
    blob = snap.git(repo, "hash-object", "-w", "--stdin", input=b"entry\n").stdout.strip()

    def tree(entries):
        return snap.git(repo, "mktree", "-z", input=b"".join(
            f"{mode} {kind} {oid}\t{name}".encode() + b"\0"
            for mode, kind, oid, name in entries
        )).stdout.decode().strip()

    parent_subdir = tree([("100644", "blob", blob.decode(), "x.txt")])
    worker_subdir = tree([("100644", "blob", blob.decode(), "y.txt")])
    parent_entry = ("040000", "tree", parent_subdir, parent_dir)
    worker_entry = ("040000", "tree", worker_subdir, worker_dir)
    base = tree([parent_entry] if existing else [])
    candidate = tree(([parent_entry] if existing else []) + [worker_entry])
    onto = tree([parent_entry, ("100644", "blob", blob.decode(), "drift.txt")])
    patch = snap.git(repo, "diff", "--binary", "--full-index", base, candidate).stdout
    before = _checkout_state(repo)
    with pytest.raises(wt.RebaseRefused) as caught:
        wt.rebase_snapshot_patch(repo, patch, worker_repo=repo, base_tree=base,
                                 candidate_tree=candidate, onto_tree=onto)
    assert caught.value.reason == "overlap"
    assert _checkout_state(repo) == before


def test_a_timed_out_check_removes_its_container(tmp_path, monkeypatch):
    # Killing the `docker run` client on a timeout leaves its container running
    # the check; the container is named so it can be removed.
    calls = []
    real_run = subprocess.run

    def run(argv, **kwargs):
        if argv[0] != "/usr/bin/docker":
            # Not Docker: e.g. `ps`, which macOS asks for this process's identity
            # when the container's owner labels are built.
            return real_run(argv, **kwargs)
        calls.append(list(argv))
        if argv[1] == "run":
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(wt.shutil, "which", lambda name: "/usr/bin/docker")
    monkeypatch.setattr(subprocess, "run", run)
    outcome = wt._run_check(tmp_path, "sleep 600", IMAGE, 1)
    assert outcome["timed_out"] is True and outcome["passed"] is False
    name = calls[0][calls[0].index("--name") + 1]
    assert name.startswith("garuda-check-")
    assert calls[1] == ["/usr/bin/docker", "rm", "--force", name]


# --- crash cleanup and failure output -------------------------------------------


def _label(argv, key):
    values = [argv[i + 1] for i in range(len(argv) - 1) if argv[i] == "--label"]
    return next(value.split("=", 1)[1] for value in values if value.split("=", 1)[0] == key)


def test_merge_check_containers_carry_the_merged_session_and_this_process(
        repo, tmp_path, monkeypatch):
    """Unlabelled, a container a killed merge left could never be swept."""
    from garuda.core import acceptance as ac

    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    meta, tree = _session(repo)
    (tree / "b.txt").write_text("b\n")
    wt.merge_session(meta, checks=["true"], image=IMAGE)
    tree_id = sh(repo, "rev-parse", "HEAD^{tree}")
    wt.check_snapshot_tree(repo, tree_id, checks=["true"], image=IMAGE, session_id="parent-1")
    merged, worker = fake_docker.calls(log)
    for argv, session in ((merged, "s1"), (worker, "parent-1")):
        assert argv[argv.index("--name") + 1].startswith("garuda-check-")
        assert _label(argv, "garuda.check") == session
        assert _label(argv, "garuda.check.pid") == str(os.getpid())
        assert _label(argv, "garuda.check.host") == ac._host_tag()


@pytest.mark.skipif(sys.platform != "linux",
                    reason="owner death is proved only on Linux (no host identity elsewhere)")
def test_runtime_recover_of_the_merged_session_removes_a_dead_merges_container(
        repo, tmp_path, monkeypatch):
    from garuda.core import acceptance as ac
    from garuda.runtime.recovery import _process_identity, recover

    asyncio.run(_run(repo, "mergedrun", isolation="worktree"))
    bin_dir = tmp_path / "bin"
    fake_docker.install(bin_dir, monkeypatch)
    child = subprocess.Popen(["sleep", "30"])
    dead = {"garuda.check": "mergedrun", "garuda.check.pid": str(child.pid),
            "garuda.check.identity": _process_identity(child.pid),
            "garuda.check.host": ac._host_tag()}
    child.kill()
    child.wait()
    live = {**dead, "garuda.check.pid": str(os.getpid()),
            "garuda.check.identity": _process_identity(os.getpid())}
    fake_docker.add_container(bin_dir, "garuda-check-dead-merge", dead)
    fake_docker.add_container(bin_dir, "garuda-check-live-merge", live)

    report = recover(SessionStore(), "mergedrun", release_dead_owner=True)

    assert fake_docker.containers(bin_dir) == ["garuda-check-live-merge"]
    assert any("removed leftover check container garuda-check-dead-merge" in note
               for note in report.notes), report.notes


def test_a_failed_merge_check_prints_its_redacted_output(repo, tmp_path, monkeypatch, capsys):
    from garuda.interfaces.main import build_parser, run_sessions

    asyncio.run(_run(repo, "failrun", isolation="worktree"))
    fake_docker.install(tmp_path / "bin", monkeypatch)
    key = "sk-ant-" + "c" * 40  # in the output only, never in the command line
    check = f"echo expected 2 got 3 in test_math; printf 'sk-ant-%s\\n' {'c' * 40}; exit 4"
    args = build_parser().parse_args(["sessions", "merge", "failrun", "--check", check,
                                      "--image", IMAGE, "--workspace", str(repo)])

    assert run_sessions(args) == 2

    err = capsys.readouterr().err
    assert "integration.check_failed" in err
    assert "the check exited 4" in err
    assert "expected 2 got 3 in test_math" in err
    assert key not in err


def test_a_check_command_with_a_secret_is_redacted_wherever_it_is_shown(
        repo, tmp_path, monkeypatch, capsys):
    """The error, the outcome and the CLI used to echo a failed check's command verbatim."""
    from garuda.interfaces.main import build_parser, run_sessions

    asyncio.run(_run(repo, "secretrun", isolation="worktree"))
    fake_docker.install(tmp_path / "bin", monkeypatch)
    key = "sk-ant-" + "e" * 40
    check = f"API_KEY={key} sh -c 'exit 5'"
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    with pytest.raises(WorktreeError) as caught:
        wt.check_snapshot_tree(repo, tree, checks=[check], image=IMAGE)
    assert key not in str(caught.value) and key not in caught.value.check["command"]
    assert "check failed: API_KEY=" in str(caught.value)
    passed = wt.check_snapshot_tree(repo, tree, checks=[f"true {key}"], image=IMAGE)
    assert key not in passed[0]["command"] and passed[0]["command"].startswith("true ")

    args = build_parser().parse_args(["sessions", "merge", "secretrun", "--check", check,
                                      "--image", IMAGE, "--workspace", str(repo)])
    assert run_sessions(args) == 2
    captured = capsys.readouterr()
    assert "integration.check_failed" in captured.err and "the check exited 5" in captured.err
    assert key not in captured.out + captured.err


def test_a_failed_check_carries_its_bounded_redacted_outcome(repo, tmp_path, monkeypatch):
    fake_docker.install(tmp_path / "bin", monkeypatch)
    key = "sk-ant-" + "d" * 40
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    with pytest.raises(WorktreeError) as caught:
        wt.check_snapshot_tree(repo, tree, checks=[f"echo {key}; yes x | head -5000; exit 1"],
                               image=IMAGE)
    failed = caught.value.check
    assert caught.value.code == "integration.check_failed"
    assert failed["exit_code"] == 1 and not failed["passed"]
    assert key not in failed["output_tail"] and 0 < len(failed["output_tail"]) <= 2000


def _check_trees_are_mounted_from_the_garuda_home(root: Path) -> None:
    """A check tree under TMPDIR is invisible to a Docker VM that shares only
    $HOME (Colima on macOS), so a correct patch failed its checks (#1160)."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("GARUDA_GLOBAL_SETTINGS", str(root / "home" / "settings.yaml"))
        mp.setenv("GARUDA_LEASES_DIR", str(root / "leases"))
        mp.setenv("GARUDA_SESSIONS_DIR", str(root / "sessions"))
        outside = root / "var-folders-tmp"  # a TMPDIR the Docker VM does not share
        outside.mkdir()
        mp.setattr(tempfile, "tempdir", str(outside))
        log = fake_docker.install(root / "bin", mp)
        repo = root / "repo"
        repo.mkdir()
        sh(repo, "init", "-q", "-b", "main")
        (repo / "app.txt").write_text("one\n")
        sh(repo, "add", ".")
        sh(repo, "commit", "-qm", "base")
        meta, tree = _session(repo)
        (tree / "b.txt").write_text("b\n")
        wt.merge_session(meta, checks=["true"], image=IMAGE)
        wt.check_snapshot_tree(repo, sh(repo, "rev-parse", "HEAD^{tree}"), checks=["true"],
                               image=IMAGE)
        home = wt.worktrees_root()
        argvs = fake_docker.calls(log)
        assert len(argvs) == 2
        for argv in argvs:
            source = Path(argv[argv.index("-v") + 1].removesuffix(":/src:ro"))
            assert source.is_relative_to(home / ".checks"), f"check tree mounted from {source}"
            assert not source.is_relative_to(outside)
        # Removed after the check, and dot-named so the worktree scan skips one.
        assert list((home / ".checks").iterdir()) == []


def test_check_trees_are_mounted_from_the_garuda_home_not_tmpdir(tmp_path):
    @contextmanager
    def system_tmpdir(prefix):
        with tempfile.TemporaryDirectory(prefix=prefix) as scratch:
            yield Path(scratch)

    assert_catches(_check_trees_are_mounted_from_the_garuda_home,
                   Fault("check tree under TMPDIR",
                         lambda mp: mp.setattr(wt, "_check_scratch", system_tmpdir),
                         "check tree mounted from"),
                   tmp_path)


def test_an_unusable_check_directory_refuses(repo, tmp_path, monkeypatch):
    fake_docker.install(tmp_path / "bin", monkeypatch)
    root = wt.worktrees_root()
    root.mkdir(parents=True)
    (root / ".checks").symlink_to(tmp_path)
    with pytest.raises(WorktreeError) as caught:
        wt.check_snapshot_tree(repo, sh(repo, "rev-parse", "HEAD^{tree}"), checks=["true"],
                               image=IMAGE)
    assert caught.value.code == "integration.check_dir_unavailable"


@pytest.mark.skipif(not fake_docker.real_image_available(),
                    reason=f"needs Docker with {fake_docker.LOCAL_IMAGE} local")
def test_real_merge_check_container_of_a_killed_garuda_is_removed_by_recover(repo, tmp_path):
    """SIGKILL mid-merge-check: the container runs on until `runtime recover` removes it."""
    import signal
    import sys
    import time

    from garuda.runtime.recovery import recover

    asyncio.run(_run(repo, "killedmerge", isolation="worktree"))
    docker = shutil.which("docker")

    def listed():
        return subprocess.run([docker, "container", "ls", "--all", "--quiet", "--filter",
                               "label=garuda.check=killedmerge"], capture_output=True,
                              text=True, timeout=30).stdout.split()

    script = ("import sys; from garuda.interfaces.main import build_parser, run_sessions; "
              "run_sessions(build_parser().parse_args(['sessions', 'merge', 'killedmerge', "
              "'--check', 'sleep 300', '--image', sys.argv[1], '--workspace', sys.argv[2]]))")
    child = subprocess.Popen([sys.executable, "-c", script, fake_docker.LOCAL_IMAGE, str(repo)],
                             cwd=Path(__file__).resolve().parents[1], start_new_session=True)
    try:
        deadline = time.time() + 60
        while not listed() and time.time() < deadline:
            time.sleep(0.5)
        assert listed(), "the merge check container never started"
        os.kill(child.pid, signal.SIGKILL)
        child.wait()
        time.sleep(1)
        assert listed(), "the container was expected to outlive the killed merge"
        report = recover(SessionStore(), "killedmerge", release_dead_owner=True)
        assert any("removed leftover check container" in note for note in report.notes), report
        assert listed() == []
    finally:
        if child.poll() is None:
            child.kill()
        for identity in listed():
            subprocess.run([docker, "rm", "--force", identity], capture_output=True, timeout=60)


# --- the checker runs as you ---------------------------------------------------


def _you(monkeypatch, uid, gid):
    from garuda.workspace import confined_acp

    monkeypatch.setattr(confined_acp.os, "getuid", lambda: uid)
    monkeypatch.setattr(confined_acp.os, "getgid", lambda: gid)


@pytest.mark.parametrize("uid, gid, user", [(1234, 2345, "1234:2345"), (0, 0, "65534:65534")])
def test_the_checker_runs_as_you_and_never_as_root(repo, tmp_path, monkeypatch, uid, gid, user):
    # The checked tree is materialized under your umask in a 0700 temporary
    # directory, which uid 65534 cannot read; only a root Garuda falls back to it.
    log = fake_docker.install(tmp_path / "bin", monkeypatch)
    _you(monkeypatch, uid, gid)
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    (outcome,) = wt.check_snapshot_tree(repo, tree, checks=["grep -q one app.txt"], image=IMAGE)
    assert outcome["passed"], outcome
    (argv,) = fake_docker.calls(log)
    for flag in (["--user", user], ["--network", "none"], ["--read-only"], ["--cap-drop", "ALL"],
                 ["--security-opt", "no-new-privileges"], ["--tmpfs", "/tmp:rw,size=256m"]):
        assert any(argv[i:i + len(flag)] == flag for i in range(len(argv))), flag
    assert any(part.endswith(":/src:ro") for part in argv)


@pytest.mark.skipif(not fake_docker.real_image_available(),
                    reason=f"needs Docker with {fake_docker.LOCAL_IMAGE} local")
def test_real_checks_read_a_private_tree(repo):
    # A worker check mounts its 0700 temporary directory itself; a merge check
    # mounts a tree written under your umask (here 077). Both must be readable.
    LOCAL_IMAGE = fake_docker.LOCAL_IMAGE
    tree = sh(repo, "rev-parse", "HEAD^{tree}")
    (outcome,) = wt.check_snapshot_tree(repo, tree, checks=["grep -q one app.txt"],
                                        image=LOCAL_IMAGE, timeout=120)
    assert outcome["passed"], outcome
    meta, worktree = _session(repo)
    (worktree / "app.txt").write_text("two\n")
    previous = os.umask(0o077)
    try:
        result = wt.merge_session(meta, checks=["grep -q two app.txt"], image=LOCAL_IMAGE,
                                  timeout=120)
        assert result.checks[0]["passed"]
        meta, worktree = _session(repo, "s2")
        (worktree / "b.txt").write_text("b\n")
        with pytest.raises(WorktreeError) as caught:  # still read-only as you
            wt.merge_session(meta, checks=["touch /src/x"], image=LOCAL_IMAGE, timeout=120)
        assert caught.value.code == "integration.check_failed"
    finally:
        os.umask(previous)
