"""Each delegate worker copy locked to its own session (#1183, ``approvals.confined_copies``).

With the setting on, every session of an owned ``delegate`` step with ``mode: edit``
runs its harness in its own user, mount and PID namespaces, where everything is
read-only but its own holder (its copy, its TMPDIR, its private harness state) and
every other copy, Garuda's records and the user's service sockets are hidden, with
a Landlock ruleset on top and a seccomp filter refusing new unix sockets.
A session's copy is frozen read-only once its closure is proved and its digest taken
then; the capture and the combine check it again. Progress records carry a chain
of digests whose last link the receipt holds; a resume reuses an earlier attempt's
records only when the chain proves, and the binding of a closure to its copy reads
Garuda's own memory, never the progress file. A host without Landlock or
unprivileged user namespaces refuses before anything starts
(``flow.copy_confinement_unavailable``).

The flow tests run the real checked flow service with the fake owned launcher of
tests/test_flow_owned_delegate_edit.py; a confined worker runs its writes in a real
subprocess under the real launcher (:func:`garuda.runtime.copy_confinement.wrap`).
The owned-worker test runs the real owned role worker and a fake ACP harness.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import combine, engine
from garuda.flows.engine import FlowRunner, FlowStopped, StepLaunch, StepResult
from garuda.runtime import copy_confinement as cc
from tests.test_flow_delegate_edit import _files
from tests.test_flow_delegate_edit import repo as _repo_fixture
from tests.test_flow_owned_delegate_edit import (
    FLOW,
    STEP,
    Owned,
    _block,
    _closure,
    _edit,
    _install,
    _interrupting,
    _journal,
    _resume,
    _run,
    _table,
    _write_config,
)
from tests.test_flow_owned_delegate_edit import _config as _owned_config
from tests.test_owned_role import case as _case_fixture

repo = _repo_fixture
case = _case_fixture  # a real lease, store and workspace
linux = pytest.mark.skipif(sys.platform != "linux", reason="owned flow checks require Linux")
confinable = pytest.mark.skipif(
    cc.unavailable_reason() is not None,
    reason="copy confinement needs Linux Landlock and unprivileged user namespaces")


def _config(*, confined=True, **kwargs):
    config = _owned_config(**kwargs)
    if confined is not None:
        config["approvals"]["confined_copies"] = confined
    return config


def _rows(flow_id, attempt=1):
    path = engine.flow_dir(SessionStore(), flow_id) / "progress" / f"{STEP}-{attempt}.delegate.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


#: What a confined worker runs in its copy: its own writes, then an attempt at each
#: target; it reports each target's errno (or "written") and its TMPDIR.
CONFINED = r'''
import json, os, pathlib, sys
for rel, text in json.loads(sys.argv[1]):
    path = pathlib.Path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
out = {}
for target in json.loads(sys.argv[2]):
    try:
        with open(target, "a") as handle:
            handle.write("forged\n")
        out[target] = "written"
    except OSError as exc:
        out[target] = exc.errno
out["TMPDIR"] = os.environ.get("TMPDIR")
print(json.dumps(out))
'''


async def _confined_run(launch, changes, targets=()):
    assert launch.confine is not None
    process = await asyncio.create_subprocess_exec(
        *cc.wrap([sys.executable, "-c", CONFINED, json.dumps(changes), json.dumps(list(targets))],
                 launch.confine),
        cwd=launch.workspace, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = await process.communicate()
    assert process.returncode == 0, err.decode()
    return json.loads(out)


# --- the setting ------------------------------------------------------------------------------


def test_the_setting_is_user_only_and_off_unless_set(tmp_path):
    assert not gy.confined_copies_enabled(gy.resolve(gy.parse(_owned_config()), None).config)
    assert gy.confined_copies_enabled(gy.resolve(gy.parse(_config()), None).config)
    with pytest.raises(gy.GarudaConfigError):
        gy.parse({"version": 1, "approvals": {"confined_copies": "yes"}})
    # A project may turn it off, never on.
    user = gy.parse(_config(confined=False))
    project = gy.parse({"version": 1, "approvals": {"confined_copies": True}})
    with pytest.raises(gy.GarudaConfigError) as widened:
        gy.resolve(user, project)
    assert widened.value.code == "config.project_widening"
    narrowed = gy.resolve(gy.parse(_config()),
                          gy.parse({"version": 1, "approvals": {"confined_copies": False}}))
    assert not gy.confined_copies_enabled(narrowed.config)


# --- setting off: unchanged -------------------------------------------------------------------


@linux
@pytest.mark.parametrize("confined", [None, False])
async def test_with_the_setting_off_an_editing_flow_runs_exactly_as_before(
        repo, monkeypatch, confined):
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config(confined=confined))
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    build, _review = engine.receipts(SessionStore(), flow_id)
    assert "confined_copies" not in build and "progress_seal" not in build
    assert all("seal" not in row for row in _rows(flow_id))
    assert all("copy_digest" not in (row.get("patch") or {}) for row in _rows(flow_id))
    assert all(launch.confine is None for launch in launcher.launches)
    copies = engine.flow_dir(SessionStore(), flow_id) / "copies"
    assert not copies.exists() or not any(copies.iterdir())


# --- unavailable confinement: a typed refusal before anything starts -------------------------


async def _never(*_args):
    raise AssertionError("never admitted")


def _dashboard_runner(repo, launcher):
    resolved = gy.load_effective(repo)
    info = repo.stat()
    return FlowRunner(SessionStore(), repo, FLOW, resolved.config["flows"][FLOW], resolved,
                      task="go", launcher=launcher,
                      operation_binding={"operation_id": str(uuid.uuid4()),
                                         "workspace_identity": [info.st_dev, info.st_ino]},
                      on_admitted=_never)


@pytest.mark.parametrize("host", ["simulated", "this-host"])
async def test_a_host_without_landlock_refuses_with_a_typed_code(repo, monkeypatch, host):
    """Any platform: a simulated host without Landlock; on macOS (or a kernel without
    it) this host itself. The engine's gate refuses an owned editing flow before its
    session, lease or any step exists."""
    if host == "simulated":
        monkeypatch.setattr(cc, "unavailable_reason", lambda: "this host (darwin) has no Landlock")
    elif cc.unavailable_reason() is None:
        pytest.skip("this host offers Landlock")
    reason = cc.unavailable_reason()
    _write_config(_config())
    launcher = Owned({})
    runner = _dashboard_runner(repo, launcher)
    assert runner.owned_flow
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == cc.UNAVAILABLE and stopped.value.step == STEP
    assert str(stopped.value) == f"{cc.UNAVAILABLE}: {cc.refusal_message(reason)}"
    assert launcher.launches == []
    assert not SessionStore().session_dir(runner.flow_session).exists()


def test_this_host_reports_why_it_cannot_confine():
    import platform

    abi = cc.landlock_abi()
    if os.uname().sysname != "Linux":
        assert abi == 0 and os.uname().sysname in cc.unavailable_reason()
    else:
        works = (abi >= 1 and platform.machine() in ("x86_64", "aarch64")
                 and cc.namespace_problem() is None)
        assert works == (cc.unavailable_reason() is None)


@linux
async def test_a_checked_cli_flow_refuses_without_landlock(repo, monkeypatch):
    monkeypatch.setattr(cc, "unavailable_reason", lambda: "this Linux kernel offers no Landlock")
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    with pytest.raises(FlowStopped) as stopped:
        await _run(repo)
    assert stopped.value.code == cc.UNAVAILABLE
    assert launcher.launches == [] and SessionStore().list_sessions() == []
    assert _files(repo) == before
    # With the setting off the same host runs it, unconfined, as before.
    _write_config(_config(confined=False))
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped


@confinable
async def test_a_harness_state_directory_holding_the_sessions_refuses(repo, monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".claude" / "sessions").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GARUDA_SESSIONS_DIR", str(home / ".claude" / "sessions"))
    _write_config(_config())
    launcher = Owned({})
    runner = _dashboard_runner(repo, launcher)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == cc.UNAVAILABLE
    assert "claude harness keeps its state in" in str(stopped.value)
    assert launcher.launches == []


# --- confined sessions: the happy path and a sibling's writes --------------------------------


@confinable
async def test_a_confined_worker_cannot_write_a_siblings_copy_or_garudas_records(
        repo, monkeypatch):
    """r1-web, live while r1-api's copy exists, tries to write into it, into the
    progress file (also through /proc/<pid>/root of the flow's own process) and into
    the real workspace: every write is refused. The combine applies exactly the
    workers' own work, once; two journal entries per attempt; one boundary after the
    combine; the reviewer's approval stays bound to the candidate."""
    seen = {}
    api_started, web_done = asyncio.Event(), asyncio.Event()

    async def api(launch, session):
        api_started.set()
        await asyncio.wait_for(web_done.wait(), 60)
        seen["api"] = await _confined_run(launch, [("src/api/a.py", "a = 2\n"),
                                                   ("src/api/new.py", "n = 1\n")])
        return StepResult(session, True, _block("notes", "api"), _closure(launch, session))

    async def web(launch, session):
        await asyncio.wait_for(api_started.wait(), 60)
        own = Path(launch.workspace).parent
        others = [p for p in own.parent.iterdir() if p != own]
        progress = (engine.flow_dir(SessionStore(), launch.flow_session) / "progress"
                    / f"{STEP}-1.delegate.jsonl").resolve()
        targets = [str(p / "work" / "src" / "api" / "evil.py") for p in others]
        targets += [str(p / "work" / "src" / "api" / "a.py") for p in others]
        targets += [str(progress), f"/proc/{os.getpid()}/root{progress}"]
        targets += [str(repo / "README.md")]
        seen["targets"] = targets
        seen["web"] = await _confined_run(launch, [("src/web/b.py", "b = 2\n")], targets)
        web_done.set()
        return StepResult(session, True, _block("notes", "web"), _closure(launch, session))

    applies = []
    real_apply = combine.apply_combination
    monkeypatch.setattr(combine, "apply_combination",
                        lambda *a, **k: (applies.append(1), real_apply(*a, **k))[1])
    launcher = Owned(_table(**{f"{STEP}:r1-api": api, f"{STEP}:r1-web": web}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    import errno

    assert len(seen["targets"]) >= 5
    # Every other copy, the progress file and the flow's own process are not there
    # at all; the workspace is read-only.
    assert {target: seen["web"][target] for target in seen["targets"]} == {
        **{target: errno.ENOENT for target in seen["targets"][:-1]},
        seen["targets"][-1]: errno.EROFS}
    files = _files(repo)
    assert files["src/api/a.py"] == "a = 2\n" and files["src/api/new.py"] == "n = 1\n"
    assert files["src/web/b.py"] == "b = 2\n" and files["README.md"] == "readme\n"
    assert "src/api/evil.py" not in files
    flow_id = outcome.flow.flow_session
    rows = _rows(flow_id)
    assert not any("forged" in json.dumps(row) for row in rows)
    # Each session ran confined to its own holder, with its own TMPDIR.
    sessions = [launch for launch in launcher.launches if launch.step_id != "review"]
    for launch in sessions:
        holder = str(Path(launch.workspace).parent.resolve())
        assert launch.confine["write"] == [holder] and launch.confine["holder"] == holder
        assert os.path.dirname(holder) in launch.confine["hide"]
        assert str(SessionStore().root.resolve()) in launch.confine["hide"]
        assert launch.confine["tmp"] == os.path.join(holder, "tmp")
    assert seen["web"]["TMPDIR"].endswith("/tmp") and "/copies/" in seen["web"]["TMPDIR"]
    # Exactly two journal entries per attempt; one boundary, after the combine.
    assert _journal(flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                 ("intent", "review", 1), ("receipt", "review", 1)]
    store = SessionStore()
    build, review = engine.receipts(store, flow_id)
    assert build["confined_copies"] is True
    assert build["progress_seal"] == rows[-1]["seal"]
    assert build["evidence_boundary"]["changed_count"] == 3
    # Combined exactly once.
    assert applies == [1]
    assert [r["status"] for r in rows if r["event"] == "combine"] == ["applying", "applied"]
    # Every record is Garuda's, sealed in a chain the receipt binds.
    origin = cc.seal_origin(flow_id, STEP, 1)
    assert cc.sealed_rows(rows, origin, build["progress_seal"]) == rows
    # Each captured worker's record carries the digest of its frozen copy.
    done = [row for row in rows if row["event"] == "worker" and row["status"] == "done"]
    assert len(done) == 2 and all(row["patch"]["copy_digest"].startswith("sha256:")
                                  for row in done)
    # The review approval: packet digest, independence.
    meta = store.load_meta(flow_id)
    approval = meta["review_approvals"][STEP]
    assert approval["packet_digest"] == meta["review"]["history"][0]["packet_digest"]
    assert approval["reviewer"]["session_id"] == review["session_id"]
    assert approval["independence"]["decision"] == "independent"
    copies = engine.flow_dir(store, flow_id) / "copies"
    assert not copies.exists() or not any(copies.iterdir())  # frozen copies deleted too


@confinable
async def test_a_closed_sessions_copy_is_frozen_before_its_capture(repo, monkeypatch):
    from garuda.flows.delegate_edit import _EditDelegate

    observed = {}
    real_capture = _EditDelegate._capture

    def capture(self, label, task):
        work = self.copies[label] / "work"
        observed[label] = (stat.S_IMODE(work.stat().st_mode) & 0o222,
                           os.access(work / "src" / "api" / "a.py", os.W_OK),
                           os.access(work, os.W_OK))
        return real_capture(self, label, task)

    monkeypatch.setattr(_EditDelegate, "_capture", capture)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    assert observed == {"r1-api": (0, False, False), "r1-web": (0, False, False)}


@confinable
async def test_a_copy_changed_after_its_capture_is_refused_at_the_combine(repo, monkeypatch):
    from garuda.flows.delegate_edit import _EditDelegate

    real_prove = _EditDelegate._prove

    def prove(self):
        # A writer outside any session (no session can) edits a captured copy.
        work = self.copies["r1-api"] / "work"
        cc.thaw(work)
        os.chmod(work / "src" / "api" / "a.py", 0o644)
        (work / "src" / "api" / "a.py").write_text("a = 666\n")
        return real_prove(self)

    monkeypatch.setattr(_EditDelegate, "_prove", prove)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    stop = outcome.flow.stopped
    assert stop is not None and stop.code == "flow.step_failed", stop
    flow_id = outcome.flow.flow_session
    assert _files(repo) == before  # nothing applied
    (build,) = engine.receipts(SessionStore(), flow_id)
    assert build["combine"]["status"] == "refused"
    assert build["combine"]["code"] == combine.COPY_CHANGED
    assert build["combine"]["task"] == "api"
    assert _journal(flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1)]
    assert [r["status"] for r in _rows(flow_id) if r["event"] == "combine"] == ["refused"]
    assert "review" not in launcher.ids()


@confinable
async def test_a_copy_changed_between_its_freeze_and_its_capture_is_never_captured(
        repo, monkeypatch):
    """Review of #1187: the digest was taken at capture, so a change made between the
    freeze and the capture (an emptied file, a chmod undoing the freeze) was captured
    and applied. The digest is taken at the freeze; the capture refuses a changed copy."""
    from garuda.flows.delegate_edit import _EditDelegate

    real_capture = _EditDelegate._capture

    def capture(self, label, task):
        if label == "r1-api":
            # A writer outside any session (no session can reach it) empties a file.
            target = self.copies[label] / "work" / "src" / "api" / "a.py"
            os.chmod(target, 0o755)
            target.write_text("")
        return real_capture(self, label, task)

    monkeypatch.setattr(_EditDelegate, "_capture", capture)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    assert outcome.flow.stopped is not None, "a changed copy was combined"
    assert _files(repo) == before  # nothing applied
    (build,) = engine.receipts(SessionStore(), outcome.flow.flow_session)
    assert build["combine"]["code"] == combine.COPY_CHANGED and build["combine"]["task"] == "api"
    assert "review" not in launcher.ids()


@confinable
async def test_a_copy_that_could_not_be_frozen_is_never_captured(repo, monkeypatch):
    real_freeze = cc.freeze

    def freeze(path):
        if any(part == "work" for part in Path(path).parts) and (Path(path) / "src/web/b.py"
                                                                  ).read_text() == "b = 2\n":
            raise PermissionError("cannot freeze")
        return real_freeze(path)

    monkeypatch.setattr(cc, "freeze", freeze)
    launcher = Owned(_table())
    _install(monkeypatch, launcher)
    _write_config(_config())
    before = _files(repo)
    outcome = await _run(repo)
    assert outcome.flow.stopped.code == "flow.step_failed", outcome.flow.stopped
    assert _files(repo) == before
    (build,) = engine.receipts(SessionStore(), outcome.flow.flow_session)
    assert build["combine"]["status"] == "not_applied"
    assert build["combine"]["code"] == combine.COPY_CHANGED and build["combine"]["task"] == "web"


# --- forged and padded progress records ------------------------------------------------------


@confinable
@pytest.mark.parametrize("forgery", ["copy-row", "padding"])
async def test_a_forged_or_padded_progress_file_is_not_fatal_to_siblings(
        repo, monkeypatch, forgery):
    """#1183's comment: a forged ``copy`` row naming the forger's copy for its sibling's
    label (or a progress file padded past 4 MiB, so later records read as missing)
    quarantined the flow. Locked to copies, no session can write the file at all, and
    the binding reads Garuda's own memory: written here by the test itself (a writer
    outside any session), the forgery is ignored and the flow completes."""
    forged = asyncio.Event()

    async def forger(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        progress = (engine.flow_dir(SessionStore(), launch.flow_session) / "progress"
                    / f"{STEP}-1.delegate.jsonl")
        own = Path(launch.workspace).parent.name
        with progress.open("a") as handle:
            if forgery == "copy-row":
                handle.write(json.dumps({"event": "copy", "attempt": 1, "label": "r1-api",
                                         "dir": own}) + "\n")
            else:
                handle.write(("x" * 1023 + "\n") * (5 * 1024))
        forged.set()
        return StepResult(session, True, _block("notes", "web"), _closure(launch, session))

    async def sibling(launch, session):
        await asyncio.wait_for(forged.wait(), 30)
        (Path(launch.workspace) / "src/api/new.py").write_text("n = 1\n")
        return StepResult(session, True, _block("notes", "api"), _closure(launch, session))

    launcher = Owned(_table(**{f"{STEP}:r1-web": forger, f"{STEP}:r1-api": sibling}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    outcome = await _run(repo)
    assert outcome.flow.completed, outcome.flow.stopped
    flow_id = outcome.flow.flow_session
    assert SessionStore().load_meta(flow_id)["flow_state"] == "completed"
    files = _files(repo)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    assert _journal(flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                 ("intent", "review", 1), ("receipt", "review", 1)]


async def _interrupted_attempt(repo, monkeypatch):
    started = asyncio.Event()
    launcher = Owned(_table(**{f"{STEP}:r1-web": _interrupting(started)}))
    _install(monkeypatch, launcher)
    _write_config(_config())
    task = asyncio.create_task(_run(repo))
    # The lead turn and both frozen copies come first: on a loaded host that can
    # outlast a fixed 30 s (#1222), so wait for the worker or for the run to end.
    waiting = asyncio.ensure_future(started.wait())
    await asyncio.wait({waiting, task}, timeout=180, return_when=asyncio.FIRST_COMPLETED)
    if not started.is_set():
        waiting.cancel()
        if not task.done():
            task.cancel()
        outcome = (await asyncio.gather(task, return_exceptions=True))[0]
        pytest.fail(f"the interrupted worker never started: {outcome}")
    deadline = asyncio.get_running_loop().time() + 120
    while True:
        flow_dir = engine.flow_dir(SessionStore(), launcher.launches[0].flow_session)
        path = flow_dir / "progress" / f"{STEP}-1.delegate.jsonl"
        if path.exists() and any(row.get("event") == "worker" and row.get("label") == "r1-api"
                                 and row.get("status") == "done"
                                 for row in map(json.loads, path.read_text().splitlines())):
            break
        assert asyncio.get_running_loop().time() < deadline, "r1-api never settled"
        await asyncio.sleep(.01)
    await asyncio.sleep(.1)
    task.cancel()
    outcome = await task
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    launcher.table[f"{STEP}:r1-web"] = _edit(("src/web/b.py", "b = 2\n"))
    return launcher, outcome.flow.flow_session


@confinable
@pytest.mark.parametrize("tamper", [None, "appended", "edited", "padded", "unsealed"])
async def test_a_resume_reuses_only_sealed_records(repo, monkeypatch, tamper):
    """A resume reuses the interrupted attempt's settled lead turn and done worker only
    when every record carries the next link of the chain whose last link the attempt's
    receipt holds. Any record appended, edited or padded since (or an attempt without
    seals) means nothing is reused: the whole attempt runs again, never a stop."""
    launcher, flow_id = await _interrupted_attempt(repo, monkeypatch)
    path = engine.flow_dir(SessionStore(), flow_id) / "progress" / f"{STEP}-1.delegate.jsonl"
    lines = path.read_text().splitlines()
    if tamper == "appended":
        lines.append(json.dumps({"event": "copy", "attempt": 1, "label": "r1-api",
                                 "dir": "0" * 32}))
    elif tamper == "edited":
        index = next(i for i, line in enumerate(lines)
                     if json.loads(line).get("label") == "r1-api"
                     and json.loads(line).get("event") == "worker")
        row = json.loads(lines[index])
        row["at"] = "2000-01-01T00:00:00+00:00"
        lines[index] = json.dumps(row)
    elif tamper == "padded":
        lines = ["x" * 1023] * (5 * 1024) + lines  # its records read past 4 MiB: lost
    elif tamper == "unsealed":
        lines = [json.dumps({k: v for k, v in json.loads(line).items() if k != "seal"})
                 for line in lines]
    if tamper:
        path.write_text("\n".join(lines) + "\n")
    ran = len(launcher.launches)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    files = _files(repo)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    again = launcher.ids()[ran:]
    if tamper is None:
        assert again == [f"{STEP}:r1-web", f"{STEP}:lead-2", "review"]
    else:
        assert sorted(again) == sorted([f"{STEP}:lead-1", f"{STEP}:r1-api", f"{STEP}:r1-web",
                                        f"{STEP}:lead-2", "review"])
    assert _journal(flow_id)[:4] == [("intent", STEP, 1), ("receipt", STEP, 1),
                                     ("intent", STEP, 2), ("receipt", STEP, 2)]


@confinable
async def test_a_done_worker_without_its_frozen_copys_digest_runs_again(repo, monkeypatch):
    """A sealed done-worker record whose patch does not name its frozen copy's digest
    (a capture not made from a frozen copy) is never reused: the worker runs again."""
    from garuda.flows.delegate_edit import _EditDelegate

    real_capture = _EditDelegate._capture

    def capture(self, label, task):
        record = real_capture(self, label, task)
        record.pop("copy_digest", None)
        return record

    monkeypatch.setattr(_EditDelegate, "_capture", capture)
    launcher, flow_id = await _interrupted_attempt(repo, monkeypatch)
    monkeypatch.setattr(_EditDelegate, "_capture", real_capture)
    ran = len(launcher.launches)
    resumed = await _resume(flow_id)
    assert resumed.flow.completed, resumed.flow.stopped
    assert launcher.ids()[ran:].count(f"{STEP}:r1-api") == 1  # not reused
    assert f"{STEP}:lead-1" not in launcher.ids()[ran:]  # its sealed lead turn is


# --- the real owned worker --------------------------------------------------------------------


def _install_writer(workspace, settings, targets, report):
    """A fake ACP harness whose prompt tries each target, reporting to ``report``."""
    fixture = workspace.parent / "confined_acp.py"
    fixture.write_text(
        "import json,os,sys\n"
        f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
        "from garuda.acp import fake_agent\n"
        "original=fake_agent._handle_prompt\n"
        "def prompt(*args,**kwargs):\n"
        "    out={}\n"
        f"    for target in {targets!r}:\n"
        "        try:\n"
        "            with open(target,'a') as handle: handle.write('x')\n"
        "            out[target]='written'\n"
        "        except OSError as exc: out[target]=exc.errno\n"
        "    out['TMPDIR']=os.environ.get('TMPDIR')\n"
        f"    open({str(report)!r},'w').write(json.dumps(out))\n"
        "    return original(*args,**kwargs)\n"
        "fake_agent._handle_prompt=prompt\n"
        "raise SystemExit(fake_agent.main(['--profile','success']))\n")
    from garuda.acp.fake_agent import MODE_AUTHORITY

    settings.write_text(yaml.safe_dump({"runtimes": [{
        "runtime_id": "owned-acp", "kind": "acp", "modes": MODE_AUTHORITY,
        "command": [sys.executable, str(fixture)], "version": "1"}],
        "capacity": {"owned-acp": 2}}))


def _session_layout(store, flow_session):
    flow_root = store.session_dir(flow_session) / "flow"
    name, other = uuid.uuid4().hex, uuid.uuid4().hex
    holder = flow_root / "copies" / name
    (holder / "work").mkdir(parents=True)
    (holder / "tmp").mkdir()
    (flow_root / "copies" / other / "work").mkdir(parents=True)
    (flow_root / "progress").mkdir()
    progress = flow_root / "progress" / f"{STEP}-1.delegate.jsonl"
    progress.write_text(json.dumps({"event": "copy", "attempt": 1, "label": "r1-api",
                                    "dir": name}) + "\n")
    return holder, flow_root / "copies" / other, progress


@confinable
async def test_the_owned_worker_runs_its_harness_locked_to_its_copy(case):
    import errno

    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, _leases, store = case
    holder, other, progress = _session_layout(store, parent.session_id)
    own = holder / "work" / "mine.txt"
    targets = [str(own), str(other / "work" / "evil.txt"), str(progress),
               str(workspace / "evil.txt"), str(holder / "tmp" / "scratch.txt")]
    report = holder / "tmp" / "report.json"
    _install_writer(workspace, Path(os.environ["GARUDA_GLOBAL_SETTINGS"]), targets, report)
    spec = cc.session_spec(holder, "owned-acp", protected=(store.root, workspace),
                           hidden=[store.root])
    launch = StepLaunch(parent.session_id, f"{STEP}:r1-api", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "edit your copy", str(holder / "work"),
                        parent.delegate(f"{parent.session_id}:{STEP}:r1-api:1"), 1, False, store,
                        require_owned=True, delegate_session=True, confine=spec)
    before = progress.read_text()
    result = await launch_step(launch)
    assert result.success, result.error
    out = json.loads(report.read_text())
    assert out[str(own)] == "written" and out[str(holder / "tmp" / "scratch.txt")] == "written"
    # Another copy and the progress file are hidden; the workspace is read-only.
    assert [out[target] for target in targets[1:4]] == [errno.ENOENT, errno.ENOENT, errno.EROFS]
    assert out["TMPDIR"] == str(holder.resolve() / "tmp")
    assert progress.read_text() == before
    assert not (other / "work" / "evil.txt").exists() and not (workspace / "evil.txt").exists()
    assert result.closure["process"]["cleanup"] == {"backend": "linux-subreaper", "echild": True}


@confinable
async def test_an_owned_request_confined_to_another_copy_is_refused_before_any_worker(case):
    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, _leases, store = case
    holder, other, _progress = _session_layout(store, parent.session_id)
    report = holder / "tmp" / "report.json"
    _install_writer(workspace, Path(os.environ["GARUDA_GLOBAL_SETTINGS"]), [], report)
    (other / "tmp").mkdir()
    spec = cc.session_spec(other, "owned-acp", protected=(store.root, workspace),
                           hidden=[store.root])
    launch = StepLaunch(parent.session_id, f"{STEP}:r1-api", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "edit your copy", str(holder / "work"),
                        parent.delegate(f"{parent.session_id}:{STEP}:r1-api:1"), 1, False, store,
                        require_owned=True, delegate_session=True, confine=spec)
    with pytest.raises(ValueError, match="its own scratch directory|name its own copy"):
        await launch_step(launch)
    assert not report.exists()




@confinable
async def test_a_padded_progress_file_never_blocks_a_later_sibling_launch(case):
    """Review of #1187: padding the progress file past 16 MiB made every later owned
    launch fail its copy binding. Locked to copies, the binding is the request's own
    confinement and the file is never read (no session can reach it anyway)."""
    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, _leases, store = case
    holder, _other, progress = _session_layout(store, parent.session_id)
    os.truncate(progress, 17 * 1024 * 1024)
    report = holder / "tmp" / "report.json"
    _install_writer(workspace, Path(os.environ["GARUDA_GLOBAL_SETTINGS"]), [], report)
    spec = cc.session_spec(holder, "owned-acp", protected=(store.root, workspace),
                           hidden=[store.root])
    launch = StepLaunch(parent.session_id, f"{STEP}:r1-api", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "edit your copy", str(holder / "work"),
                        parent.delegate(f"{parent.session_id}:{STEP}:r1-api:1"), 1, False, store,
                        require_owned=True, delegate_session=True, confine=spec)
    result = await launch_step(launch)
    assert result.success, result.error
    assert report.exists()


@pytest.mark.parametrize("case_", ["another-holder", "not-work", "not-copies"])
def test_a_confinement_not_naming_the_sessions_own_copy_is_refused(case_, tmp_path):
    from garuda.runtime.owned_role import _check_confinement

    def spec_for(holder):
        holder = str(holder)
        return {"version": cc.SPEC_VERSION, "holder": holder, "write": [holder], "state": [],
                "hide": [os.path.dirname(holder)], "files": ["/dev/null"],
                "tmp": os.path.join(holder, "tmp")}

    holder = tmp_path / "flow" / "copies" / ("a" * 32)
    _check_confinement(spec_for(holder), str(holder / "work"))
    if case_ == "another-holder":
        bad, where = spec_for(tmp_path / "flow" / "copies" / ("b" * 32)), holder / "work"
    elif case_ == "not-work":
        bad, where = spec_for(holder), holder / "scratch"
    else:
        elsewhere = tmp_path / "flow" / "delegate" / ("a" * 32)
        bad, where = spec_for(elsewhere), elsewhere / "work"
    with pytest.raises(ValueError):
        _check_confinement(bad, str(where))
    with pytest.raises(ValueError):
        _check_confinement(spec_for(holder), None)


def test_only_a_delegate_session_request_is_ever_confined():
    from garuda.runtime.role_worker import _confined

    spec = {"version": cc.SPEC_VERSION}
    with _confined({"confine": None, "delegate_session": True}):
        assert cc.launch_argv(["harness"]) == ["harness"]
    with pytest.raises(ValueError):
        _confined({"confine": spec, "delegate_session": False})
    with _confined({"confine": spec, "delegate_session": True}):
        assert cc._ACTIVE.get() is spec


def test_a_closure_binds_only_garudas_own_copy_when_confined(tmp_path):
    from types import SimpleNamespace

    from garuda.flows.delegate_edit import _EditDelegate

    run = _EditDelegate.__new__(_EditDelegate)
    holder = tmp_path / "copies" / ("a" * 32)
    (holder / "work").mkdir(parents=True)
    (tmp_path / "copies" / ("b" * 32) / "work").mkdir(parents=True)
    run.confined, run.copies = True, {"r1-api": holder}
    launch = SimpleNamespace(step_id=f"{STEP}:r1-api", workspace=str(holder / "work"))
    assert run._session_directory(launch) == holder / "work"
    launch.workspace = str(tmp_path / "copies" / ("b" * 32) / "work")
    assert run._session_directory(launch) is None
    launch.step_id = f"{STEP}:r1-web"
    assert run._session_directory(launch) is None


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_the_setting_off_removes_copies_exactly_as_before(tmp_path):
    """Off, a removal never changes a mode (a read-only leftover stays as it is);
    only a run locked to copies thaws its frozen copies to delete them."""
    from garuda.flows.delegate_edit import _remove

    for frozen in (False, True):
        root = tmp_path / f"holder-{frozen}"
        (root / "work" / "d").mkdir(parents=True)
        (root / "work" / "d" / "f").write_text("x")
        cc.freeze(root / "work")
        _remove(root, frozen=frozen)
        if frozen:
            assert not root.exists()
        else:
            assert (root / "work" / "d" / "f").exists()
            assert stat.S_IMODE((root / "work").stat().st_mode) & 0o222 == 0
            cc.thaw(root)


# --- the launcher and its parts ---------------------------------------------------------------


def _holder(tmp_path):
    holder = tmp_path / "flow" / "copies" / ("a" * 32)
    (holder / "work").mkdir(parents=True)
    sibling = tmp_path / "flow" / "copies" / ("b" * 32) / "work"
    sibling.mkdir(parents=True)
    (sibling / "f").write_text("sibling\n")
    return holder, sibling


def _inside(spec, code, *args, cwd, env=None):
    return subprocess.run(cc.wrap([sys.executable, "-c", code, *map(str, args)], spec),
                          cwd=cwd, capture_output=True, text=True, timeout=120,
                          env={**os.environ, **(env or {})})


#: Every kind of write, each on its own name: done or the errno.
WRITES = r'''
import json, os, sys
target, directory, sibling = sys.argv[1:4]
join = os.path.join
ops = [
    ("write", lambda: open(target, "a").write("x")),
    ("truncate", lambda: os.truncate(target, 0)),
    ("chmod", lambda: os.chmod(target, 0o777)),
    ("utime", lambda: os.utime(target, (0, 0))),
    ("link", lambda: os.link(target, join(directory, "hard"))),
    ("rename", lambda: os.rename(target, target + ".moved")),
    ("unlink", lambda: os.unlink(target + ".moved")),
    ("mkdir", lambda: os.mkdir(join(directory, "made"))),
    ("symlink", lambda: os.symlink("x", join(directory, "sym"))),
    ("rmdir", lambda: os.rmdir(join(directory, "sub"))),
    ("mkfifo", lambda: os.mkfifo(join(directory, "fifo"))),
]
out = {}
for name, op in ops:
    try:
        op()
        out[name] = "done"
    except OSError as exc:
        out[name] = exc.errno
out["sibling"] = os.path.exists(sibling)
print(json.dumps(out))
'''


@confinable
def test_the_launcher_refuses_every_write_outside_its_holder(tmp_path):
    """Review of #1187: Landlock ABI 1 let a session truncate, chmod and utime any file
    outside its holder. In its own mount namespace everything else is read-only:
    every kind of write fails with EROFS, and another copy is not there at all."""
    import errno

    holder, sibling = _holder(tmp_path)
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "f").write_text("keep\n")
    os.utime(outside / "f", (1_000_000_000, 1_000_000_000))
    before = os.stat(outside / "f")
    (holder / "work" / "sub").mkdir()
    (holder / "work" / "f").write_text("mine\n")
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    work = holder / "work"
    done = _inside(spec, WRITES, outside / "f", outside, sibling / "f", cwd=work)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out.pop("sibling") is False
    assert out == {name: errno.EROFS for name in out}
    after = os.stat(outside / "f")
    assert (outside / "f").read_text() == "keep\n" and (outside / "sub").is_dir()
    assert (after.st_mode, after.st_mtime, after.st_size) == (
        before.st_mode, before.st_mtime, before.st_size)
    assert sorted(p.name for p in outside.iterdir()) == ["f", "sub"]
    assert (sibling / "f").read_text() == "sibling\n"
    # The same writes in its own copy all work.
    done = _inside(spec, WRITES, work / "f", work, sibling / "f", cwd=work)
    assert done.returncode == 0, done.stderr
    own = json.loads(done.stdout)
    own.pop("sibling")
    assert own == {name: "done" for name in own}


SERVICES = r'''
import json, os, shutil, socket, subprocess, sys
pid, service, bus, run_user, marker = sys.argv[1:6]
out = {}
try:
    os.kill(int(pid), 0)
    out["kill"] = "done"
except OSError as exc:
    out["kill"] = exc.errno
try:
    open(f"/proc/{pid}/environ", "rb").read()
    out["environ"] = "read"
except OSError as exc:
    out["environ"] = exc.errno
for name, address in (("service", service), ("bus", bus), ("abstract", "\0garuda-1183")):
    try:
        sock = socket.socket(socket.AF_UNIX)
        sock.connect(address)
        out[name] = "connected"
    except OSError as exc:
        out[name] = exc.errno
out["env"] = sorted(k for k in ("SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                                "TMUX") if k in os.environ)
out["run_user"] = sorted(os.listdir(run_user)) if os.path.isdir(run_user) else None
if shutil.which("systemd-run"):
    out["systemd_run"] = subprocess.run(
        ["systemd-run", "--user", "--quiet", "sh", "-c", f"echo escaped > {marker}"],
        capture_output=True, timeout=30).returncode
print(json.dumps(out))
'''


@confinable
def test_the_launcher_cuts_every_same_uid_service_route(tmp_path):
    """Review of #1187: through the user's systemd (``systemd-run --user``), a bus, an
    agent or tmux socket, or a signal, a session could act outside its holder. Inside:
    no other process exists for it, no unix socket can be made, the runtime directory
    is empty and the variables naming those services are gone."""
    import errno
    import shutil
    import socket
    import tempfile
    import time

    holder, _sibling = _holder(tmp_path)
    short = tempfile.mkdtemp(dir="/tmp")  # a long tmp_path overruns the 108-byte AF_UNIX limit
    service = os.path.join(short, "service.sock")
    server = socket.socket(socket.AF_UNIX)
    server.bind(service)
    server.listen(4)
    server.setblocking(False)
    victim = subprocess.Popen(["sleep", "60"])
    run_user = f"/run/user/{os.getuid()}"
    bus = os.path.join(run_user, "bus")
    marker = tmp_path / "escaped"
    try:
        spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
        done = _inside(spec, SERVICES, victim.pid, service, bus, run_user, marker,
                       cwd=holder / "work",
                       env={"SSH_AUTH_SOCK": service, "DBUS_SESSION_BUS_ADDRESS":
                            f"unix:path={service}", "TMUX": f"{service},1,0",
                            "XDG_RUNTIME_DIR": run_user})
        assert done.returncode == 0, done.stderr
        out = json.loads(done.stdout)
        assert out["kill"] == errno.ESRCH and out["environ"] == errno.ENOENT
        assert (out["service"], out["bus"], out["abstract"]) == (errno.EACCES,) * 3
        assert out["env"] == []
        if os.path.isdir(run_user):
            assert out["run_user"] == []
        if "systemd_run" in out and os.path.exists(bus):
            # The bus exists on this host: the route is real, and it is cut.
            assert out["systemd_run"] != 0
        time.sleep(1)
        assert not marker.exists()
        with pytest.raises(BlockingIOError):
            server.accept()
        assert victim.poll() is None
    finally:
        victim.kill()
        victim.wait()
        server.close()
        shutil.rmtree(short, ignore_errors=True)


STATE = r'''
import json, os, sys
home = os.environ["HOME"]
out = {"login": open(os.path.join(home, sys.argv[1])).read()}
for name in sys.argv[2].split(","):
    try:
        open(os.path.join(home, name), "a").write("x")
        out[name] = "written"
    except OSError as exc:
        out[name] = exc.errno
for name in sys.argv[3].split(","):
    path = os.path.join(home, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write("mine")
    out[name] = "written"
try:
    os.chmod(os.path.join(home, sys.argv[1]), 0o644)
    out["chmod"] = "done"
except OSError as exc:
    out["chmod"] = exc.errno
out["listing"] = sorted(os.listdir(os.path.join(home, sys.argv[4])))
print(json.dumps(out))
'''


def _home(tmp_path):
    home = tmp_path / "home"
    claude, codex = home / ".claude", home / ".codex"
    for path, text in ((claude / "settings.json", "{}"), (claude / ".credentials.json", "login"),
                       (claude / "CLAUDE.md", "rules"), (claude / "hooks" / "h.sh", "true"),
                       (claude / "sessions" / "old.json", "old"),
                       (claude / "projects" / "p" / "MEMORY.md", "memory"),
                       (codex / "config.toml", "model = 'x'"), (codex / "auth.json", "login"),
                       (codex / "state_5.sqlite", "db"), (codex / "sessions" / "old.jsonl", "old")):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return home


def _tree(root):
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*"))
            if p.is_file()}


@confinable
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_harness_keeps_its_own_state_and_its_configuration_stays_read_only(tmp_path,
                                                                            harness):
    """Review of #1187: a session could write ``~/.claude/settings.json`` hooks (or
    ``~/.codex/config.toml``) that later unconfined sessions run. The harness's state
    entries are now its own (private, empty, deleted with its holder); its login and
    configuration stay the real ones, read-only, and nothing new can be made there."""
    import errno

    holder, _sibling = _holder(tmp_path)
    home = _home(tmp_path)
    before = _tree(home)
    spec = cc.session_spec(holder, harness, home=str(home))
    if harness == "claude":
        args = (".claude/.credentials.json",
                ".claude/settings.json,.claude/CLAUDE.md,.claude/hooks/h.sh,.claude/new-state",
                ".claude/sessions/new.json,.claude/projects/w/x.jsonl", ".claude/sessions")
    else:
        args = (".codex/auth.json", ".codex/config.toml,.codex/new-state",
                ".codex/state_5.sqlite,.codex/sessions/s.jsonl", ".codex/sessions")
    done = _inside(spec, STATE, *args, cwd=holder / "work", env={"HOME": str(home)})
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["login"] == "login" and out["chmod"] == errno.EROFS
    for name in args[1].split(","):
        assert out[name] == errno.EROFS, name
    for name in args[2].split(","):
        assert out[name] == "written", name
    # The real sessions are not its own: it sees only what it wrote.
    assert out["listing"] == (["new.json"] if harness == "claude" else ["s.jsonl"])
    assert _tree(home) == before  # nothing reached the real directories
    private = holder / "state" / "0"
    for name in args[2].split(","):
        assert (private / name.split("/", 1)[1]).read_text() == "mine"


@confinable
async def test_a_state_directory_inside_the_workspace_refuses(repo, monkeypatch):
    """Review of #1187: the overlap check went one way only. A harness state directory
    inside the workspace (``HOME`` is the workspace) refuses as well."""
    _write_config(_config())
    (repo / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(repo))
    launcher = Owned({})
    runner = _dashboard_runner(repo, launcher)
    with pytest.raises(FlowStopped) as stopped:
        await runner.run()
    assert stopped.value.code == cc.UNAVAILABLE
    assert "overlaps" in str(stopped.value)
    assert launcher.launches == []


def test_a_state_directory_overlap_is_refused_both_ways(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    state = str((home / ".claude").resolve())
    assert cc.state_conflict(["claude"], [home / ".claude" / "sessions"], str(home))
    assert cc.state_conflict(["claude"], [home], str(home))  # the workspace holds it
    assert cc.state_conflict(["claude"], [state], str(home))
    assert cc.state_conflict(["claude"], [tmp_path / "elsewhere", None], str(home)) is None
    assert cc.state_conflict(["codex"], [home], str(home)) is None  # no ~/.codex here


def test_the_launcher_never_starts_a_harness_it_could_not_confine(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "unavailable_reason", lambda: None)
    holder, _sibling = _holder(tmp_path)
    marker = tmp_path / "started"
    good = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    for spec in ({**good, "write": [good["holder"], str(tmp_path)]},  # an extra write root
                 {**good, "version": 1},
                 {**good, "state": [{"path": str(tmp_path / "missing"), "private": None}]}):
        done = subprocess.run(cc.wrap([sys.executable, "-c", f"open({str(marker)!r},'w')"],
                                      spec), cwd=holder / "work", capture_output=True,
                              text=True, timeout=60)
        assert done.returncode == 126, (spec, done.stderr)
        assert cc.UNAVAILABLE in done.stderr
        assert not marker.exists()


@confinable
def test_landlock_alone_refuses_every_abi1_write_outside(tmp_path):
    """The second lock on its own (no namespace): every ABI 1 write right is handled,
    so making or removing a directory, a symlink or a FIFO outside is refused too."""
    holder, _sibling = _holder(tmp_path)
    outside = tmp_path / "outside"
    (outside / "sub").mkdir(parents=True)
    (outside / "f").write_text("keep\n")
    code = ("import json,os,sys\n"
            f"sys.path.insert(0,{str(Path(__file__).resolve().parents[1])!r})\n"
            "from garuda.runtime import copy_confinement as cc\n"
            "cc.apply({'write':[sys.argv[1]],'state':[],'files':['/dev/null']})\n"
            "d=sys.argv[2];out={}\n"
            "for name,op in (('mkdir',lambda:os.mkdir(d+'/m')),('symlink',lambda:os.symlink('x',d+'/s')),"
            "('rmdir',lambda:os.rmdir(d+'/sub')),('mkfifo',lambda:os.mkfifo(d+'/p')),"
            "('unlink',lambda:os.unlink(d+'/f')),('write',lambda:open(d+'/f','a').write('x')),"
            "('own',lambda:os.mkdir(sys.argv[1]+'/work/m'))):\n"
            "    try: op(); out[name]='done'\n"
            "    except OSError as e: out[name]=e.errno\n"
            "print(json.dumps(out))\n")
    done = subprocess.run([sys.executable, "-c", code, str(holder), str(outside)],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out.pop("own") == "done"
    assert out == {name: 13 for name in out}  # EACCES


def test_a_host_blocking_user_namespaces_refuses(monkeypatch):
    """The probe tries the namespaces for real in a child; one that fails (here, a
    child refused as a blocked host would refuse it) is a typed refusal's reason."""
    monkeypatch.setattr(cc, "_PROBED", [])
    monkeypatch.setattr(cc, "_PROBE", "import sys;sys.stderr.write("
                        "'PermissionError: [Errno 1] Operation not permitted\\n');sys.exit(1)")
    assert "Operation not permitted" in cc.namespace_problem()
    if cc._linux() and cc.landlock_abi() >= 1:
        reason = cc.unavailable_reason()
        assert "unprivileged user namespaces are blocked" in reason
        assert "Operation not permitted" in reason


def test_a_copy_digest_sees_every_change(tmp_path):
    root = tmp_path / "work"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f").write_text("one")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref")
    os.symlink("f", root / "d" / "link")
    first = cc.copy_digest(root)
    assert cc.copy_digest(root) == first
    changes = [lambda: (root / "d" / "f").write_text("two"),
               lambda: (root / "d" / "g").write_text(""),
               lambda: os.chmod(root / "d" / "f", 0o600),
               lambda: os.chmod(root / "d", 0o500),
               lambda: (os.chmod(root / "d", 0o755), os.unlink(root / "d" / "link"),
                        os.symlink("g", root / "d" / "link")),
               lambda: (root / ".git" / "HEAD").write_text("other"),
               lambda: (root / "e").mkdir()]
    seen = {first}
    for change in changes:
        change()
        now = cc.copy_digest(root)
        assert now not in seen
        seen.add(now)


def test_freeze_removes_every_write_bit_and_thaw_lets_garuda_delete(tmp_path):
    import shutil

    root = tmp_path / "work"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f").write_text("one")
    os.symlink("d/f", root / "link")
    cc.freeze(root)
    for path in (root, root / "d", root / "d" / "f"):
        assert stat.S_IMODE(os.lstat(path).st_mode) & 0o222 == 0, path
    if os.geteuid() != 0:
        with pytest.raises(OSError):
            (root / "d" / "new").write_text("x")
    cc.thaw(root)
    shutil.rmtree(root)
    assert not root.exists()


def test_the_progress_chain_proves_only_garudas_own_records():
    origin = cc.seal_origin("flow", STEP, 1)
    rows, link = [], origin
    for index in range(4):
        row = {"event": "worker", "n": index, "at": "now"}
        link = cc.seal(link, row)
        rows.append({**row, "seal": link})
    assert cc.sealed_rows(rows, origin, link) == rows
    assert cc.sealed_rows(rows, origin, None) is None
    assert cc.sealed_rows(rows[:-1], origin, link) is None  # truncated
    assert cc.sealed_rows(rows, cc.seal_origin("flow", STEP, 2), link) is None  # another attempt
    forged = {"event": "copy", "label": "r1-api", "dir": "0" * 32}
    assert cc.sealed_rows(rows + [{**forged, "seal": cc.seal(link, forged)}], origin, link) is None
    edited = [dict(row) for row in rows]
    edited[1]["n"] = 9
    assert cc.sealed_rows(edited, origin, link) is None
    assert cc.sealed_rows([rows[1], rows[0], *rows[2:]], origin, link) is None
    assert cc.sealed_rows([], origin, origin) is None


def test_a_spec_names_only_its_holder_and_hides_every_other_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "unavailable_reason", lambda: None)
    home = _home(tmp_path)
    holder = (tmp_path / "flow" / "copies" / ("a" * 32))
    holder.mkdir(parents=True)
    holder = holder.resolve()
    roots = tmp_path / "sessions"
    roots.mkdir()
    spec = cc.session_spec(holder, "claude", home=str(home), hidden=[roots])
    assert spec["holder"] == str(holder) and spec["write"] == [str(holder)]
    assert spec["files"] == ["/dev/null"] and spec["tmp"] == str(holder / "tmp")
    assert str(holder.parent) in spec["hide"] and str(roots.resolve()) in spec["hide"]
    claude = str((home / ".claude").resolve())
    assert spec["state"] == [{"path": claude, "private": ["projects", "sessions"]}]
    assert cc.valid_spec(spec, str(holder))
    codex = cc.session_spec(holder, "codex", home=str(home))
    assert codex["state"] == [{"path": str((home / ".codex").resolve()),
                               "private": ["sessions", "state_5.sqlite"]}]
    (home / ".cache" / "claude-cli-nodejs").mkdir(parents=True)
    whole = cc.session_spec(holder, "claude", home=str(home))["state"][1]
    assert whole == {"path": str((home / ".cache" / "claude-cli-nodejs").resolve()),
                     "private": None}
    assert cc.session_spec(holder, "some-other-harness", home=str(home))["state"] == []
    with pytest.raises(cc.ConfinementUnavailable):
        cc.session_spec(holder, "claude", home=str(home), protected=[home / ".claude" / "x"])
    other = str(tmp_path / "flow" / "copies" / ("b" * 32))
    for bad in ({**spec, "write": [str(holder), claude]},  # an extra write root
                {**spec, "write": [other]},
                {**spec, "files": ["/dev/null", "/dev/tty"]},
                {**spec, "files": []},
                {**spec, "tmp": str(tmp_path)},
                {**spec, "holder": other},
                {**spec, "hide": [h for h in spec["hide"] if h != str(holder.parent)]},
                {**spec, "hide": [*spec["hide"], "relative"]},
                {**spec, "state": [{"path": str(holder / "work"), "private": []}]},
                {**spec, "state": [{"path": str(tmp_path), "private": []}]},  # holds the holder
                {**spec, "state": [{"path": claude, "private": ["../x"]}]},
                {**spec, "state": [{"path": "relative", "private": []}]},
                {**spec, "version": 1},
                {**spec, "extra": True}):
        assert not cc.valid_spec(bad, str(holder)), bad


def test_the_unix_socket_filter_refuses_only_new_unix_sockets():
    program = cc.unix_socket_filter("x86_64")
    assert program[1][3] == 0xC000003E and program[5][3] == 41 and program[7][3] == 1
    assert program[8][3] == 0x7FFF0000 and program[9][3] == 0x00050000 | 13
    assert cc.unix_socket_filter("aarch64")[5][3] == 198


PROC_WRITE = r'''
try:
    with open("/proc/self/comm", "w") as handle:
        handle.write("renamed")
    print("written")
except OSError as exc:
    print(exc.errno)
'''


@confinable
def test_the_launchers_landlock_is_in_force_on_top_of_the_namespaces(tmp_path):
    """The second lock is really applied: the namespace's own ``/proc`` is a writable
    mount, so only Landlock refuses a write to the session's own ``/proc/self/comm``
    (and to any other path outside its holder that a mount would allow)."""
    import errno

    holder, _sibling = _holder(tmp_path)
    spec = cc.session_spec(holder, None, home=str(tmp_path / "nohome"))
    done = _inside(spec, PROC_WRITE, cwd=holder / "work")
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(errno.EACCES)]


@confinable
async def test_a_confinement_on_a_research_scratch_session_is_refused(case):
    """A confinement names an editing session's copy; one on any other delegate
    session (its own scratch directory) is refused before any worker starts."""
    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, _leases, store = case
    holder, _other, _progress = _session_layout(store, parent.session_id)
    scratch = store.session_dir(parent.session_id) / "flow" / "delegate" / f"{STEP}-1" / "r1-api"
    scratch.mkdir(parents=True)
    report = holder / "tmp" / "report.json"
    _install_writer(workspace, Path(os.environ["GARUDA_GLOBAL_SETTINGS"]), [], report)
    spec = cc.session_spec(holder, "owned-acp", protected=(store.root, workspace),
                           hidden=[store.root])
    launch = StepLaunch(parent.session_id, f"{STEP}:r1-api", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "research", str(scratch),
                        parent.delegate(f"{parent.session_id}:{STEP}:r1-api:1"), 1, False, store,
                        require_owned=True, delegate_session=True, confine=spec)
    with pytest.raises(ValueError, match="name its own copy"):
        await launch_step(launch)
    assert not report.exists()


def test_a_socket_an_environment_variable_names_is_hidden(tmp_path):
    import shutil
    import socket
    import tempfile

    short = tempfile.mkdtemp(dir="/tmp")  # tmp_path overruns AF_UNIX's 104/108-byte limit
    deep = os.path.join(short, "a", "b", "c")
    os.makedirs(deep)
    server = socket.socket(socket.AF_UNIX)
    path = os.path.join(deep, "agent.sock")
    try:
        server.bind(path)
        holder = tmp_path / "flow" / "copies" / ("a" * 32)
        for environ in ({"SSH_AUTH_SOCK": path}, {"DBUS_SESSION_BUS_ADDRESS": f"unix:path={path}"},
                        {"TMUX": f"{path},1,0"}):
            assert os.path.realpath(path) in cc.hidden_paths(str(holder), environ=environ)
        assert os.path.realpath(path) not in cc.hidden_paths(str(holder), environ={})
    finally:
        server.close()
        shutil.rmtree(short, ignore_errors=True)
