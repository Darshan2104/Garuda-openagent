"""Garuda-managed harness versions (``harnesses.managed_versions``, #1056).

All fakes: a fake ``npm`` on PATH installs a fake harness (a shell script
that answers ``--version`` and otherwise runs ``garuda.acp.fake_agent``), and
another fake copy sits on PATH answering 9.9.9. No real npm, model or network.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shlex
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from garuda.config.agent_home import global_settings_path
from garuda.config.garuda_yaml import user_path
from garuda.core.sessions import SessionStore
from garuda.flows.engine import StepResult
from garuda.runtime import managed_harnesses as mh
from garuda.runtime import strict_store as ss
from garuda.runtime.roles import RolePlan
from tests.test_flow_review import APPROVE, _config
from tests.test_flows import _block
from tests.test_flows import repo as _repo
from tests.test_runtime_cli import _main, _on_path

repo = _repo
REPO = Path(__file__).resolve().parents[1]
RESETS_AT = 1795705200  # the fake agent's `_claude/rateLimit.resetsAt`

BIN = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "{version}"; exit 0; fi
echo "{version}" >> {marker}
profile=success
[ -f {limit} ] && profile=claude-usage-limit-legacy
PYTHONPATH={repo} exec {python} -m garuda.acp.fake_agent --profile "$profile"
"""

NPM = """#!{python}
import json, os, sys
with open({log!r}, "a") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_NPM_FAIL"):
    sys.exit(3)
_, _, prefix, spec = sys.argv[1:]
version = spec.rsplit("@", 1)[1]
package = os.path.join(prefix, "node_modules", "pkg")
os.makedirs(package)
os.makedirs(os.path.join(prefix, "node_modules", ".bin"))
script = os.path.join(package, "cli.sh")
with open(script, "w") as handle:
    handle.write({template!r}.replace("{{version}}", version))
os.chmod(script, 0o755)
# npm links each executable into node_modules/.bin.
os.symlink(os.path.join("..", "pkg", "cli.sh"),
           os.path.join(prefix, "node_modules", ".bin", os.environ.get("FAKE_NPM_BIN", "fake-h")))
"""


def _settings(*, managed: bool | None = True, extra: dict | None = None) -> None:
    document = {"runtimes": [{
        "runtime_id": "fakeacp", "kind": "acp", "command": ["fake-h"], "version": "1",
        "version_args": ["fake-h", "--version"], "version_pattern": r"^(\d+\.\d+\.\d+)",
        "setup": "Install the fake harness."}]}
    if managed is not None:
        document["harnesses"] = {"managed_versions": managed}
    document.update(extra or {})
    path = global_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    """A fake npm and a PATH copy of the harness answering 9.9.9."""
    marker, limit, log = tmp_path / "launched", tmp_path / "limited", tmp_path / "npm.log"
    template = BIN.replace("{marker}", shlex.quote(str(marker))).replace(
        "{limit}", shlex.quote(str(limit))).replace(
        "{repo}", shlex.quote(str(REPO))).replace("{python}", shlex.quote(sys.executable))
    tools = tmp_path / "tools"
    tools.mkdir()
    npm = tools / "npm"
    npm.write_text(NPM.format(python=sys.executable, log=str(log), template=template))
    npm.chmod(0o755)
    on_path = tools / "fake-h"
    on_path.write_text(template.replace("{version}", "9.9.9"))
    on_path.chmod(0o755)
    _on_path(monkeypatch, tools)
    _settings()
    return SimpleNamespace(marker=marker, limit=limit, log=log, tools=tools, on_path=on_path)


def _launched(fakes) -> list[str]:
    return fakes.marker.read_text().split() if fakes.marker.exists() else []


def _discover():
    from garuda.interfaces.runtime_cli import configured_catalog

    catalog = configured_catalog(".")
    return next(r for r in catalog.discover(only=frozenset({"fakeacp"})) if r.runtime_id == "fakeacp")


# -- install -----------------------------------------------------------------------------


def test_install_runs_npm_side_by_side_and_pins(fakes):
    path = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    root = mh.root()
    assert path == root / "fakeacp" / "1.0.0" / "node_modules" / ".bin" / "fake-h"
    argv = json.loads(fakes.log.read_text().splitlines()[0])
    assert argv[0] == "install" and argv[1] == "--prefix" and argv[3] == "fake-pkg@1.0.0"
    assert Path(argv[2]).parent == root / "fakeacp"  # a staging dir, renamed when complete
    assert mh.pinned("fakeacp") == {"version": "1.0.0", "bin": "fake-h", "package": "fake-pkg"}
    record = _discover()
    assert record.executable == str(path) and record.version == "1.0.0"
    # Installed versions are reused; a second version sits beside the first.
    mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    assert len(fakes.log.read_text().splitlines()) == 1
    mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    assert mh.pinned("fakeacp")["version"] == "2.0.0"
    assert not (root / "fakeacp" / "1.0.0").exists()  # neither pinned nor held: pruned


@pytest.mark.parametrize("version", ["latest", "^1.0.0", "1.0", "../1.0.0", "1.0.0/x"])
def test_install_refuses_a_version_that_is_not_exact(fakes, version):
    with pytest.raises(mh.ManagedHarnessError):
        mh.install("fakeacp", version, package="fake-pkg", bin_name="fake-h")
    assert not fakes.log.exists()
    assert not (mh.root() / "fakeacp").exists() or not any((mh.root() / "fakeacp").iterdir())


def test_a_failed_or_impossible_install_leaves_nothing(fakes, monkeypatch):
    monkeypatch.setenv("FAKE_NPM_FAIL", "1")
    with pytest.raises(mh.ManagedHarnessError, match="failed"):
        mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    assert list((mh.root() / "fakeacp").iterdir()) == []
    monkeypatch.delenv("FAKE_NPM_FAIL")
    monkeypatch.setenv("FAKE_NPM_BIN", "other")  # the package lacks the harness's executable
    with pytest.raises(mh.ManagedHarnessError, match="no executable"):
        mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    assert list((mh.root() / "fakeacp").iterdir()) == []
    monkeypatch.setenv("PATH", str(fakes.tools.parent))  # no npm
    with pytest.raises(mh.ManagedHarnessError, match="npm is not on PATH"):
        mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    assert mh.pinned("fakeacp") is None


def test_runtime_install_command(fakes, monkeypatch, capsys):
    code, out = _main(monkeypatch, capsys, "runtime", "install", "fakeacp", "1.0.0",
                      "--package", "fake-pkg")
    assert code == 0 and "fakeacp 1.0.0 pinned at" in out
    assert mh.pinned("fakeacp")["bin"] == "fake-h"  # the manifest's command
    code, out = _main(monkeypatch, capsys, "runtime", "install", "fakeacp", "1.1.0")
    assert code == 2 and "pass --package" in out


# -- flag off: exactly today's -----------------------------------------------------------


def test_flag_off_is_todays_lookup(fakes, monkeypatch, capsys):
    from garuda.interfaces import onboarding
    from garuda.interfaces.runtime_cli import configured_catalog
    from garuda.runtime.recovery_schedule import _resolved_executable

    mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    monkeypatch.setenv("FAKE_NPM_BIN", "codex")
    mh.install(mh.CODEX_CLI, "0.163.0")
    codex = fakes.tools / "codex"
    codex.write_text("#!/bin/sh\necho codex-cli 0.1.0\n")
    codex.chmod(0o755)
    _settings(managed=None)  # the setting absent: off
    assert not mh.enabled()
    record = _discover()
    assert record.executable == str(fakes.on_path) and record.version == "9.9.9"
    assert _resolved_executable("codex", required=True) == str(codex.resolve())
    codes = [d.code for d in onboarding._harness_diagnostics(configured_catalog("."), {"fakeacp"})]
    assert "harness.unpinned" not in codes and "harness.path_differs_from_pin" not in codes
    code, out = _main(monkeypatch, capsys, "runtime", "install", "fakeacp", "1.0.1",
                      "--package", "fake-pkg")
    assert code == 2 and "harnesses.managed_versions is off" in out
    with mh.launching(SimpleNamespace(load_meta=lambda _s: pytest.fail("meta read")), "flow"):
        assert mh._SCOPE.get() is None
    _settings(managed=False)
    assert _discover().executable == str(fakes.on_path)


# -- doctor ------------------------------------------------------------------------------


def test_doctor_reports_the_copy_that_launches_and_a_differing_path_copy(fakes):
    from garuda.interfaces import onboarding
    from garuda.interfaces.runtime_cli import configured_catalog

    def harness_lines():
        return [d for d in onboarding._harness_diagnostics(configured_catalog("."), {"fakeacp"})
                if d.message.startswith("fakeacp")]

    unpinned = harness_lines()
    assert [d.code for d in unpinned][-1] == "harness.unpinned"
    path = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    lines = harness_lines()
    head, note = lines[-2], lines[-1]
    assert f"fakeacp 1.0.0 at {path}" in head.message
    assert note.code == "harness.path_differs_from_pin" and note.level == "warning"
    assert str(fakes.on_path) in note.message and "9.9.9" in note.message
    assert "pinned 1.0.0" in note.message
    fakes.on_path.unlink()  # no PATH copy: nothing to compare
    assert harness_lines()[-1].code != "harness.path_differs_from_pin"


def test_doctor_reports_an_invalid_setting(fakes):
    from garuda.interfaces import onboarding

    _settings(managed=None, extra={"harnesses": {"managed_versions": "yes"}})
    found = [d for d in onboarding._global_settings_diagnostics() if d.code == "settings.invalid"]
    assert any("harnesses" in d.message and "true or false" in d.message for d in found)
    assert not mh.enabled()
    _settings(managed=None, extra={"harnesses": {"pinned": True}})
    assert any("unknown key" in d.message for d in onboarding._global_settings_diagnostics())


# -- flows: upgrade during a pause -------------------------------------------------------


@pytest.fixture
def flow(fakes, repo, monkeypatch):
    from garuda.flows.quota_recovery import FlowRecovery, RecoveryStore
    from garuda.flows.service import FlowExecutionService

    config = _config(max_rounds=1)
    config["roles"]["coder"] = {"harness": "claude"}
    user_path().parent.mkdir(parents=True, exist_ok=True)
    user_path().write_text(yaml.safe_dump(config))
    ss.write_document(RecoveryStore().root / "settings.json", {"version": 1, "enabled": True})
    clock = SimpleNamespace(now=RESETS_AT - 3600.0)
    monkeypatch.setattr("garuda.flows.quota_recovery.time", SimpleNamespace(time=lambda: clock.now))

    async def never_probe(_recovery):
        raise AssertionError("a Claude limit is never probed")

    async def launch(request):
        from garuda.flows.launch import _acp

        if request.step_id == "build":
            # The real ACP launcher, on the fake harness (managed or PATH).
            fake = dataclasses.replace(request, role_plan=RolePlan("coder", "fakeacp", "acp",
                                                                   permissions="auto"))
            result = await _acp(fake)
            if result.quota_wait or not result.success:
                return result
            (repo / "a.txt").write_text(f"build {request.attempt}\n")
            return StepResult(result.session_id, True, _block("patch", "a.txt"),
                              closure={"status": "closed"})
        output = (_block("plan", "edit a.txt") if request.step_id == "plan"
                  else _block("review", APPROVE))
        return StepResult(str(uuid.uuid4()), True, output, closure={"status": "closed"})

    monkeypatch.setattr(FlowRecovery, "probe", never_probe)
    monkeypatch.setattr("garuda.flows.launch.launch_step", launch)
    return SimpleNamespace(repo=repo, clock=clock, service=FlowExecutionService(),
                           tick=lambda: FlowRecovery().tick())


async def _paused(flow, fakes):
    fakes.limit.write_text("")
    first = await flow.service.run("pbr", "ship it", str(flow.repo))
    assert first.flow.stopped.code == "flow.quota_wait"
    return first.flow.flow_session


async def _resume(flow, fakes):
    fakes.limit.unlink()
    flow.clock.now = RESETS_AT + 3600
    return await flow.tick()


async def test_an_upgrade_during_a_pause_resumes_on_the_admitted_copy(flow, fakes, monkeypatch,
                                                                      capsys):
    first = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    sid = await _paused(flow, fakes)
    assert _launched(fakes) == ["1.0.0"]
    admission = SessionStore().load_meta(sid)["harness_admission"]
    assert admission["harnesses"]["fakeacp"] == {"executable": str(first), "version": "1.0.0",
                                                 "managed": True}
    hold = json.loads((mh.root() / "holds" / f"{sid}.json").read_text())
    assert hold["paths"] == [str(first)]

    # flow show names the admitted copy (text and JSON).
    code, shown = _main(monkeypatch, capsys, "flow", "show", sid)
    assert code == 0 and f"harness fakeacp: 1.0.0 at {first} (managed)" in shown
    code, shown = _main(monkeypatch, capsys, "flow", "show", sid, "--json")
    assert json.loads(shown)["harness_admission"] == admission

    # Upgrade while paused: the pin moves, the PATH copy changes too.
    second = mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    fakes.on_path.write_text(fakes.on_path.read_text().replace("9.9.9", "9.9.10"))
    assert first.exists()  # held by the paused flow: kept through install's prune
    assert mh.prune() == [] and first.exists()

    done = await _resume(flow, fakes)
    assert done["flows"][0]["state"] == "completed"
    assert _launched(fakes) == ["1.0.0", "1.0.0"]  # the resumed step ran the admitted copy
    # The flow ended: its hold is gone and 1.0.0 with it; the pin stays.
    assert not (mh.root() / "holds" / f"{sid}.json").exists()
    assert not (mh.root() / "fakeacp" / "1.0.0").exists() and second.exists()

    # A new flow runs on the current pin.
    result = await flow.service.run("pbr", "again", str(flow.repo))
    assert result.flow.stopped is None
    assert _launched(fakes)[-1] == "2.0.0"


async def test_a_gone_admitted_copy_refuses_instead_of_using_another(flow, fakes):
    import shutil

    from garuda.acp.catalog import AcpUnavailableError, discover_for_launch
    from garuda.interfaces.runtime_cli import configured_catalog

    mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    sid = await _paused(flow, fakes)
    mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    shutil.rmtree(mh.root() / "fakeacp" / "1.0.0")  # removed by hand
    with mh.launching(SessionStore(), sid), pytest.raises(AcpUnavailableError) as refused:
        discover_for_launch(configured_catalog(".").registry, "fakeacp")
    assert "1.0.0 this flow was admitted with" in str(refused.value)
    before = _launched(fakes)
    # The resumed step refuses as a missing harness does today.
    with pytest.raises(AcpUnavailableError, match="1.0.0 this flow was admitted with"):
        await _resume(flow, fakes)
    assert _launched(fakes) == before  # neither 2.0.0 nor the PATH copy ran
    assert SessionStore().load_meta(sid)["flow_state"] != "completed"


async def test_flag_off_flow_records_and_holds_nothing(flow, fakes):
    mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    _settings(managed=None)
    sid = await _paused(flow, fakes)
    assert _launched(fakes) == ["9.9.9"]  # the PATH copy, as today
    assert "harness_admission" not in SessionStore().load_meta(sid)
    assert not (mh.root() / "holds").exists()


async def test_a_flow_records_the_path_copy_of_an_unpinned_harness(flow, fakes, monkeypatch,
                                                                    capsys):
    sid = await _paused(flow, fakes)
    entry = SessionStore().load_meta(sid)["harness_admission"]["harnesses"]["fakeacp"]
    assert entry == {"executable": str(fakes.on_path), "version": "9.9.9", "managed": False}
    code, shown = _main(monkeypatch, capsys, "flow", "show", sid)
    assert f"harness fakeacp: 9.9.9 at {fakes.on_path}" in shown and "(managed)" not in shown


# -- Codex quota recovery ----------------------------------------------------------------


def test_quota_recovery_records_the_pinned_codex_cli_and_keeps_it(fakes, monkeypatch):
    from garuda.flows.quota_recovery import RecoveryStore
    from garuda.runtime.recovery_schedule import _resolved_executable

    monkeypatch.setenv("FAKE_NPM_BIN", "codex")
    pinned = mh.install(mh.CODEX_CLI, "0.163.0")
    argv = json.loads(fakes.log.read_text().splitlines()[0])
    assert argv[-1] == "@openai/codex@0.163.0"
    recorded = _resolved_executable("codex", required=True)
    assert recorded == str(pinned.resolve())
    assert recorded.startswith(str((mh.root() / mh.CODEX_CLI / "0.163.0").resolve()))
    # Quota recovery records it; a newer pin keeps the recorded copy.
    ss.write_document(RecoveryStore().root / "settings.json",
                      {"version": 1, "enabled": True, "codex_executable": recorded})
    mh.install(mh.CODEX_CLI, "0.164.0")
    assert Path(recorded).exists()
    assert _resolved_executable("codex", required=True).startswith(
        str((mh.root() / mh.CODEX_CLI / "0.164.0").resolve()))


def test_a_dead_hold_is_released(fakes, tmp_path):
    first = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    store = SessionStore(tmp_path / "sessions")
    sid = str(uuid.uuid4())
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    mh.admit(store, sid)
    mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    assert first.exists()  # a live (running) flow holds it
    store.update_meta(sid, {"flow_state": "stopped"})
    assert mh.prune() == [] and first.exists()  # a stopped flow may still resume
    import shutil

    shutil.rmtree(store.session_dir(sid))  # the session was deleted
    assert mh.prune() == [mh.root() / "fakeacp" / "1.0.0"]
    assert not (mh.root() / "holds" / f"{sid}.json").exists()
    assert os.listdir(mh.root() / "fakeacp") == ["2.0.0", "current"] or set(
        os.listdir(mh.root() / "fakeacp")) == {"2.0.0", "current"}


# -- owned worker, admitted-path checks, fail-closed reads -------------------------------


async def test_an_owned_worker_step_launches_the_admitted_copy(fakes, tmp_path, monkeypatch):
    """Checked and dashboard flows launch through the owned worker (role_worker)."""
    from garuda.acp.catalog import discover_for_launch
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime import role_worker
    from garuda.runtime.role_request import freeze_acp, freeze_role

    first = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    store = SessionStore(tmp_path / "sessions")
    sid = str(uuid.uuid4())
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    store.update_meta(sid, {"harness_admission": mh.admit(store, sid)})
    second = mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    launched = []

    async def run(*_a, catalog, runtime_id, **_k):
        _manifest, record = discover_for_launch(catalog.registry, runtime_id)
        launched.append(record.executable)
        return {"session_id": "owned-1", "status": "completed", "reply": "ok"}

    monkeypatch.setattr("garuda.interfaces.runtime_cli.run_acp_task", run)
    role = RolePlan(role="coder", runtime_id="fakeacp", kind="acp")
    request = {"kind": "acp", "role": freeze_role(role), "sessions_root": str(store.root),
               "session_id": "owned-1", "prompt": "p", "workspace": str(tmp_path),
               "no_edits": True, "manifest": freeze_acp(prepare_runtime_catalog(tmp_path),
                                                        "fakeacp")}

    class _Control:
        approve = None

    result = await role_worker.execute({"request": {**request, "flow": {"flow_session": sid}}},
                                       _Control())
    assert result["success"] is True and launched == [str(first)]
    # Outside a flow (or a flow given by name only) the current pin launches.
    await role_worker.execute({"request": {**request, "flow": "f"}}, _Control())
    assert launched[-1] == str(second)


def test_an_admitted_path_outside_the_store_is_refused(fakes, tmp_path):
    from garuda.acp.catalog import AcpUnavailableError, discover_for_launch
    from garuda.interfaces.runtime_cli import configured_catalog

    mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    store = SessionStore(tmp_path / "sessions")
    sid = str(uuid.uuid4())
    store.begin(sid, task="t", model="m", agent="a", workspace=str(tmp_path))
    for entry, refusal in [
            ({"executable": str(fakes.on_path), "version": "1.0.0", "managed": True},
             "1.0.0 this flow was admitted with"),
            ({"executable": None, "version": None, "managed": True, "error": "pin is damaged"},
             "damaged pin: pin is damaged")]:
        store.update_meta(sid, {"harness_admission": {"version": 1,
                                                      "harnesses": {"fakeacp": entry}}})
        with mh.launching(store, sid), pytest.raises(AcpUnavailableError) as refused:
            discover_for_launch(configured_catalog(".").registry, "fakeacp")
        assert refusal in str(refused.value) and "None" not in str(refused.value)


def test_unreadable_recovery_settings_prune_nothing(fakes, monkeypatch):
    first = mh.install("fakeacp", "1.0.0", package="fake-pkg", bin_name="fake-h")
    mh.install("fakeacp", "2.0.0", package="fake-pkg", bin_name="fake-h")
    assert not first.exists()
    third = mh.install("fakeacp", "3.0.0", package="fake-pkg", bin_name="fake-h")
    mh._write_json(mh.root() / "fakeacp" / "current",
                   {"version": "2.0.0", "bin": "fake-h", "package": "fake-pkg"})

    def unreadable(self):
        raise ValueError("unsupported document version")

    monkeypatch.setattr("garuda.flows.quota_recovery.RecoveryStore.settings", unreadable)
    assert mh.prune() == [] and third.exists()  # it may be the recorded Codex CLI


def test_recovery_disable_falls_back_when_the_codex_cli_pin_is_gone(fakes, monkeypatch):
    import shutil

    from garuda.runtime.recovery_schedule import _resolved_executable

    monkeypatch.setenv("FAKE_NPM_BIN", "codex")
    mh.install(mh.CODEX_CLI, "0.163.0")
    shutil.rmtree(mh.root() / mh.CODEX_CLI / "0.163.0")
    with pytest.raises(FileNotFoundError):
        _resolved_executable("codex", required=True)  # enable still refuses
    found = shutil.which("codex")  # today's lookup, as before the pin
    today = str(Path(found).resolve()) if found else None
    assert _resolved_executable("codex", required=False) == today
    (mh.root() / mh.CODEX_CLI / "current").write_text("{damaged")
    assert _resolved_executable("codex", required=False) == today
