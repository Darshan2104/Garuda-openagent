"""Each delegate worker copy locked to its own session (#1183, ``approvals.confined_copies``).

With the setting on, every session of an owned ``delegate`` step with ``mode: edit``
runs its harness under a Landlock ruleset that allows writes only beneath its own
holder (its copy and its TMPDIR), its harness's state directories and ``/dev/null``.
A session's copy is frozen read-only once its closure is proved, its digest taken
before the capture and checked again at the combine. Progress records carry a chain
of digests whose last link the receipt holds; a resume reuses an earlier attempt's
records only when the chain proves, and the binding of a closure to its copy reads
Garuda's own memory, never the progress file. A host without Landlock refuses before
anything starts (``flow.copy_confinement_unavailable``).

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
landlock = pytest.mark.skipif(cc.unavailable_reason() is not None,
                              reason="copy confinement needs Linux Landlock")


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
    abi = cc.landlock_abi()
    if sys.platform != "linux":
        assert abi == 0 and os.uname().sysname in cc.unavailable_reason()
    else:
        assert (abi >= 1) == (cc.unavailable_reason() is None)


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


@landlock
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
    assert "claude harness writes its state in" in str(stopped.value)
    assert launcher.launches == []


# --- confined sessions: the happy path and a sibling's writes --------------------------------


@landlock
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
        targets += [str(progress), f"/proc/{os.getpid()}/root{progress}", str(repo / "README.md")]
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
    assert {target: seen["web"][target] for target in seen["targets"]} == {
        target: errno.EACCES for target in seen["targets"]}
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
        assert launch.confine["write"][0] == holder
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


@landlock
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


@landlock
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


@landlock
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


@landlock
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
    await asyncio.wait_for(started.wait(), 30)
    for _ in range(3000):
        flow_dir = engine.flow_dir(SessionStore(), launcher.launches[0].flow_session)
        path = flow_dir / "progress" / f"{STEP}-1.delegate.jsonl"
        if path.exists() and any(row.get("event") == "worker" and row.get("label") == "r1-api"
                                 and row.get("status") == "done"
                                 for row in map(json.loads, path.read_text().splitlines())):
            break
        await asyncio.sleep(.01)
    await asyncio.sleep(.1)
    task.cancel()
    outcome = await task
    assert outcome.flow.stopped.code == engine.INTERRUPTED_STOP
    launcher.table[f"{STEP}:r1-web"] = _edit(("src/web/b.py", "b = 2\n"))
    return launcher, outcome.flow.flow_session


@landlock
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


@landlock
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


@landlock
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
    spec = cc.session_spec(holder, "owned-acp", protected=(store.root, workspace))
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
    for target in targets[1:4]:
        assert out[target] == errno.EACCES, target
    assert out["TMPDIR"] == str(holder.resolve() / "tmp")
    assert progress.read_text() == before
    assert not (other / "work" / "evil.txt").exists() and not (workspace / "evil.txt").exists()
    assert result.closure["process"]["cleanup"] == {"backend": "linux-subreaper", "echild": True}


@landlock
async def test_an_owned_request_confined_to_another_copy_is_refused_before_any_worker(case):
    from garuda.flows.launch import launch_step
    from garuda.runtime.roles import RolePlan

    workspace, parent, _leases, store = case
    holder, other, _progress = _session_layout(store, parent.session_id)
    report = holder / "tmp" / "report.json"
    _install_writer(workspace, Path(os.environ["GARUDA_GLOBAL_SETTINGS"]), [], report)
    (other / "tmp").mkdir()
    spec = cc.session_spec(other, "owned-acp", protected=(store.root, workspace))
    launch = StepLaunch(parent.session_id, f"{STEP}:r1-api", "builder",
                        RolePlan("builder", "owned-acp", "acp", permissions="auto"),
                        "edit your copy", str(holder / "work"),
                        parent.delegate(f"{parent.session_id}:{STEP}:r1-api:1"), 1, False, store,
                        require_owned=True, delegate_session=True, confine=spec)
    with pytest.raises(ValueError, match="confinement does not name its own copy"):
        await launch_step(launch)
    assert not report.exists()


@pytest.mark.parametrize("case_", ["another-holder", "not-a-copy"])
async def test_a_confinement_not_naming_the_sessions_own_copy_is_refused(case_, tmp_path):
    from garuda.runtime.owned_role import _check_confinement

    holder = tmp_path / "flow" / "copies" / ("a" * 32)
    (holder / "work").mkdir(parents=True)
    spec = {"version": 1, "write": [str(holder)], "files": ["/dev/null"],
            "tmp": str(holder / "tmp")}
    _check_confinement(spec, str(holder / "work"))
    if case_ == "another-holder":
        other = tmp_path / "flow" / "copies" / ("b" * 32)
        bad = dict(spec, write=[str(other)], tmp=str(other / "tmp"))
        where = str(holder / "work")
    else:
        bad, where = spec, str(tmp_path / "flow" / "delegate" / "build-1" / "r1-api")
    with pytest.raises(ValueError):
        _check_confinement(bad, where)
    with pytest.raises(ValueError):
        _check_confinement(spec, None)


# --- the launcher and its parts ---------------------------------------------------------------


def test_the_launcher_never_starts_a_harness_it_could_not_confine(tmp_path):
    marker = tmp_path / "started"
    spec = {"version": 1, "write": [str(tmp_path / "missing")], "files": ["/dev/null"],
            "tmp": str(tmp_path / "tmp")}
    done = subprocess.run(cc.wrap([sys.executable, "-c", f"open({str(marker)!r},'w')"], spec),
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 126
    assert cc.UNAVAILABLE in done.stderr
    assert not marker.exists()


@landlock
def test_the_launcher_allows_only_its_holder_and_reads_everything(tmp_path):
    holder, other = tmp_path / "copies" / "a", tmp_path / "copies" / "b"
    (holder / "work").mkdir(parents=True)
    (other / "work").mkdir(parents=True)
    (other / "work" / "f").write_text("sibling\n")
    spec = cc.session_spec(holder, None)
    code = ("import os,sys\n"
            "print(open(sys.argv[1]).read().strip())\n"
            "open('mine','w').write('x')\n"
            "os.rename('mine','renamed')\n"
            "for p in sys.argv[1:]:\n"
            "    try: open(p,'a'); print('written')\n"
            "    except OSError as e: print(e.errno)\n"
            "try: os.unlink(sys.argv[1]); print('unlinked')\n"
            "except OSError as e: print(e.errno)\n")
    done = subprocess.run(cc.wrap([sys.executable, "-c", code, str(other / "work" / "f"),
                                   str(tmp_path / "new")], spec),
                          cwd=holder / "work", capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["sibling", "13", "13", "13"]
    assert (holder / "work" / "renamed").exists() and (other / "work" / "f").exists()


def test_a_copy_digest_sees_every_change(tmp_path):
    root = tmp_path / "work"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f").write_text("one")
    first = cc.copy_digest(root)
    assert cc.copy_digest(root) == first
    changes = [lambda: (root / "d" / "f").write_text("two"),
               lambda: (root / "d" / "g").write_text(""),
               lambda: os.chmod(root / "d" / "f", 0o600),
               lambda: os.symlink("f", root / "d" / "link"),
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


def test_a_spec_names_its_holder_first_and_the_state_directories(tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "unavailable_reason", lambda: None)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    holder = tmp_path / "flow" / "copies" / ("a" * 32)
    holder.mkdir(parents=True)
    spec = cc.session_spec(holder, "claude", home=str(home))
    assert spec["write"] == [str(holder.resolve()), str((home / ".claude").resolve())]
    assert spec["files"] == ["/dev/null"] and spec["tmp"] == str(holder.resolve() / "tmp")
    assert cc.valid_spec(spec, str(holder.resolve()))
    assert cc.session_spec(holder, "some-other-harness", home=str(home))["write"] == [
        str(holder.resolve())]
    with pytest.raises(cc.ConfinementUnavailable):
        cc.session_spec(holder, "claude", home=str(home), protected=[home / ".claude" / "x"])
    assert not cc.valid_spec({**spec, "write": [str(tmp_path)]}, str(holder.resolve()))
    assert not cc.valid_spec({**spec, "tmp": str(tmp_path)}, str(holder.resolve()))
