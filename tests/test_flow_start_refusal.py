"""A flow step whose harness refuses to start settles as a failed attempt.

``run_acp_task`` raises a role refusal (``role.start_failed``,
``role.adapter_mismatch``, ``role.options_unproven``, ...) after the attempt's
intent is journaled. When the runtime proved its harness never ran or was
closed and reaped, the attempt gets a normal ``stopped`` receipt with the
refusal's code, and ``garuda flow resume`` runs the step again as a new
attempt. A refusal whose harness is not proved gone is quarantined at once,
and the quarantine names the start failure instead of a dead flow process.
"""

from __future__ import annotations

import json
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine
from garuda.flows.engine import FlowRunner, StepResult
from garuda.runtime.roles import RoleRefused
from garuda.workspace.lease import LeaseStore
from tests.test_flows import _git


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


ONE = (
    "version: 1\nroles:\n  coder: {harness: fakeacp}\n"
    "flows:\n  one:\n    steps:\n      - {id: work, role: coder}\n"
)


def _flow_id() -> str:
    return next(m["session_id"] for m in SessionStore().list_sessions() if m.get("flow"))


def test_a_start_refusal_settles_and_resume_runs_a_new_attempt(repo, tmp_path, monkeypatch, capsys):
    from tests.test_runtime_cli import _install_shim, _main, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="logged-out")
    _trusted_settings(tmp_path, monkeypatch)
    gy.user_path().parent.mkdir(parents=True, exist_ok=True)
    gy.user_path().write_text(ONE)

    code, out = _main(monkeypatch, capsys, "flow", "run", "one", "-t", "do it", "--workspace", str(repo))
    assert code != 0 and "role.start_failed" in out, out
    flow_id = _flow_id()
    store = SessionStore()
    meta = store.load_meta(flow_id)
    assert meta["flow_state"] == "stopped"
    assert meta["flow_stop"]["code"] == "role.start_failed"
    assert meta["flow_stop"]["refused"] is True  # a settled refusal, as its receipt says
    (receipt,) = engine.receipts(store, flow_id)
    assert receipt["status"] == "stopped" and receipt["success"] is False
    assert receipt["stop"]["code"] == "role.start_failed"
    assert receipt["stop"]["refused"] is True
    assert "could not start on fakeacp" in receipt["stop"]["message"]
    assert [e["event"] for e in engine.journal(store, flow_id)] == ["intent", "receipt"]
    assert engine.unsettled_attempts(store, flow_id) == []
    # The step session settled; nothing holds the workspace.
    assert store.load_meta(receipt["session_id"])["status"] == "failed"
    assert LeaseStore().holders_of(repo) == []

    # Logged in again: the resume runs the step as attempt 2, never quarantined.
    _install_shim(tmp_path / "bin", profile="success")
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    assert json.loads([line for line in out.splitlines() if line.startswith("{")][-1]) == {"flow_session": flow_id, "state": "completed"}
    attempts = [(r["step"], r["attempt"], r["status"]) for r in engine.receipts(store, flow_id)]
    assert attempts == [("work", 1, "stopped"), ("work", 2, "done")]
    assert [e["event"] for e in engine.journal(store, flow_id)] == ["intent", "receipt", "intent", "receipt"]


async def test_run_acp_task_marks_a_start_refusal_closed_only_after_close(tmp_path, monkeypatch):
    from garuda.acp.adapter import AcpRuntime
    from garuda.interfaces.runtime_cli import run_acp_task
    from garuda.runtime.roles import RolePlan
    from tests.test_runtime_cli import _git_workspace, _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="logged-out")
    _trusted_settings(tmp_path, monkeypatch)
    ws = _git_workspace(tmp_path)
    plan = RolePlan(role="coder", runtime_id="fakeacp", kind="acp")

    with pytest.raises(RoleRefused) as caught:
        await run_acp_task(
            "x", runtime_id="fakeacp", workspace=str(ws), role_plan=plan, emit=lambda *_a: None
        )
    assert caught.value.code == "role.start_failed"
    assert caught.value.harness_closed is True

    async def unproved_close(self):
        raise RuntimeError("process group survived")

    monkeypatch.setattr(AcpRuntime, "close", unproved_close)
    with pytest.raises(RoleRefused) as caught:
        await run_acp_task(
            "x", runtime_id="fakeacp", workspace=str(ws), role_plan=plan, emit=lambda *_a: None
        )
    assert caught.value.code == "role.start_failed"
    assert caught.value.harness_closed is False


async def test_an_unproved_start_refusal_is_quarantined_naming_the_start_failure(repo):
    config = gy.resolve(
        gy.parse(
            {
                "version": 1,
                "roles": {"coder": {"harness": "native"}},
                "flows": {"one": {"steps": [{"id": "work", "role": "coder"}]}},
            }
        ),
        None,
    )
    flow = config.config["flows"]["one"]

    async def refused(_launch):
        exc = RoleRefused("role.start_failed", "role coder could not start on fakeacp: boom")
        exc.harness_closed = False  # its runtime did not close cleanly
        raise exc

    store = SessionStore()
    result = await FlowRunner(store, repo, "one", flow, config, task="t", launcher=refused).run()
    assert result.stopped.code == "flow.cleanup_unproved"
    assert "role.start_failed" in str(result.stopped)
    assert "could not prove" in str(result.stopped)
    meta = store.load_meta(result.flow_session)
    assert meta["flow_state"] == "quarantined"
    (receipt,) = engine.receipts(store, result.flow_session)
    assert receipt["status"] == "quarantined"
    assert receipt["start_refusal"]["code"] == "role.start_failed"

    async def must_not_run(launch):
        raise AssertionError(f"{launch.step_id} was replayed")

    with pytest.raises(engine.FlowStopped) as caught:
        await FlowRunner(
            store,
            repo,
            "one",
            flow,
            config,
            task="t",
            launcher=must_not_run,
            flow_session=result.flow_session,
        ).run(resume=True)
    assert caught.value.code == "flow.quarantined"
    message = str(caught.value)
    assert "role.start_failed" in message and "could not start on fakeacp" in message
    assert "process stopped before it settled" not in message
    assert LeaseStore().holders_of(repo) == []


async def test_a_launcher_refusal_before_its_intent_writes_no_receipt(repo):
    """A refusal before the intent is journaled (no attempt launched) is unchanged."""
    config = gy.resolve(
        gy.parse(
            {
                "version": 1,
                "roles": {"coder": {"harness": "native"}},
                "flows": {"one": {"steps": [{"id": "work", "role": "coder"}]}},
            }
        ),
        None,
    )

    async def admission(_plan):
        raise RoleRefused("role.model_unavailable", "not offered")

    runner = FlowRunner(
        SessionStore(),
        repo,
        "one",
        config.config["flows"]["one"],
        config,
        task="t",
        launcher=lambda _l: StepResult(str(uuid.uuid4()), True, ""),
    )
    original = runner._run_step

    async def run_step(step, done, lease, **kw):
        return await original(step, done, lease, review_admission=admission, **kw)

    runner._run_step = run_step
    result = await runner.run()
    assert result.stopped.code == "role.model_unavailable"
    assert engine.receipts(SessionStore(), result.flow_session) == []
    assert engine.journal(SessionStore(), result.flow_session) == []
