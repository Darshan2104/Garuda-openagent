"""An ACP flow step's consult grant is inert and says so (#927).

Flow steps attach no consult host, so a role's ``consult`` targets cannot be used there.
The step session records ``consult_exposure`` (``consult.transport_unsupported``) and
``flow run`` / ``flow show`` print it once per step attempt. The flow tests drive real ACP
steps against ``garuda.acp.fake_agent``.
"""

import asyncio
import json

import pytest

from garuda.config import garuda_yaml as gy
from garuda.consult import handshake, view
from garuda.core.sessions import SessionStore
from garuda.runtime.roles import RolePlan
from tests.test_approval_allow_list import _install, repo  # noqa: F401  (fixture)

INERT = {"exposed": False, "code": "consult.transport_unsupported",
         "reason": "flow steps do not attach a consult host"}
LINE = "consult not offered: consult.transport_unsupported: flow steps do not attach a consult host"


def _config(consult, harness="fakeacp"):
    coder = {"harness": harness, **({"consult": consult} if consult else {})}
    return {"version": 1, "roles": {"coder": coder, "planner": {"harness": "fakeacp"}},
            "flows": {"one": {"steps": [{"id": "build", "role": "coder",
                                         "outputs": ["summary"]}]}}}


def _runner(path, consult):
    from garuda.flows.engine import FlowRunner
    from garuda.flows.launch import launch_step

    resolved = gy.resolve(gy.parse(_config(consult)), None)
    flow = json.loads(json.dumps(resolved.config["flows"]["one"]))
    return FlowRunner(SessionStore(), path, "one", flow, resolved, task="build it",
                      launcher=launch_step)


async def test_an_acp_step_with_a_consult_grant_records_and_reports_it_once(
        repo, tmp_path, monkeypatch, capsys):  # noqa: F811
    from garuda.flows import engine
    from tests.test_runtime_cli import _main

    _install(tmp_path, monkeypatch, None)
    calls = []
    real = handshake.record_unattached
    monkeypatch.setattr(handshake, "record_unattached",
                        lambda *a, **k: calls.append(k["targets"]) or real(*a, **k))
    result = await asyncio.wait_for(_runner(repo, ["planner"]).run(), 90)
    store = SessionStore()
    (receipt,) = engine.receipts(store, result.flow_session)
    meta = store.load_meta(receipt["session_id"])
    assert meta["consult_exposure"] == INERT
    assert calls == [("planner",)]  # once per attempt
    assert view.step_exposure_lines(store, receipt) == [LINE]
    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                      "--workspace", str(repo))
    assert code == 0, out
    assert out.count(LINE) == 1 and f"    {LINE}" in out


async def test_a_role_without_consult_targets_records_nothing(repo, tmp_path, monkeypatch):  # noqa: F811
    from garuda.flows import engine

    _install(tmp_path, monkeypatch, None)
    result = await asyncio.wait_for(_runner(repo, None).run(), 90)
    store = SessionStore()
    (receipt,) = engine.receipts(store, result.flow_session)
    assert "consult_exposure" not in store.load_meta(receipt["session_id"])
    assert view.step_exposure_lines(store, receipt) == []


def test_exposure_lines_cover_parallel_members_and_skip_unreadable_sessions(monkeypatch):
    store = SessionStore()
    metas = {"s1": {"consult_exposure": INERT}, "s2": {}, "s3": {"consult_exposure": INERT}}

    def load_meta(sid, **_k):
        return metas[sid]

    monkeypatch.setattr(store, "load_meta", load_meta)
    assert view.step_exposure_lines(store, {"session_id": "s1"}) == [LINE]
    assert view.step_exposure_lines(store, {"session_id": "s2"}) == []
    member = {"session_id": None, "members": [{"role": "critic", "session_id": "s3"},
                                              {"role": "other", "session_id": "s2"}]}
    assert view.step_exposure_lines(store, member) == [f"critic: {LINE}"]
    assert view.step_exposure_lines(store, {"session_id": "gone"}) == []


def test_plan_role_carries_the_consult_targets_outside_the_record(tmp_path):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime.roles import plan_role

    catalog = prepare_runtime_catalog(str(tmp_path))
    with_grant = plan_role(gy.resolve(gy.parse(_config(["planner"], "native")), None, cli_role="coder"),
                           catalog)
    without = plan_role(gy.resolve(gy.parse(_config(None, "native")), None, cli_role="coder"), catalog)
    assert with_grant.consult_targets == ("planner",) and without.consult_targets == ()
    assert "consult_targets" not in with_grant.record()


def test_record_unattached_without_targets_records_nothing():
    class Store:
        def update_meta(self, *_a):
            raise AssertionError("nothing to record")

    assert handshake.record_unattached(Store(), "s", targets=()) is None
    recorded, printed = [], []

    class Recording:
        def update_meta(self, sid, patch):
            recorded.append((sid, patch))

    assert handshake.record_unattached(Recording(), "s", targets=("planner",),
                                       emit=printed.append) == INERT
    assert recorded == [("s", {"consult_exposure": INERT})]
    assert printed == [f"[garuda] {LINE}"]


@pytest.mark.parametrize("targets, expected", [(("planner",), {"consult_unattached": ["planner"]}),
                                               ((), {})])
async def test_an_owned_worker_passes_the_role_consult_grant(tmp_path, monkeypatch, targets,
                                                              expected):
    from garuda.agents.setup import prepare_runtime_catalog
    from garuda.runtime import role_worker
    from garuda.runtime.role_request import freeze_acp, freeze_role, role_from_document

    role = RolePlan(role="coder", runtime_id="codex", kind="acp", consult_targets=targets)
    frozen = json.loads(json.dumps(freeze_role(role)))
    assert tuple(role_from_document(frozen).consult_targets) == targets
    seen = {}

    async def answer(*_a, **kwargs):
        seen.update(kwargs)
        return {"session_id": "owned-1", "status": "completed", "reply": "ok"}

    monkeypatch.setattr("garuda.interfaces.runtime_cli.run_acp_task", answer)
    payload = {"request": {
        "kind": "acp", "role": frozen, "sessions_root": str(tmp_path / "sessions"),
        "session_id": "owned-1", "prompt": "p", "workspace": str(tmp_path), "flow": "f",
        "no_edits": True, "manifest": freeze_acp(prepare_runtime_catalog(tmp_path), "codex")}}

    class Control:
        approve = None

    await role_worker.execute(payload, Control())
    got = {k: list(v) for k, v in seen.items() if k == "consult_unattached"}
    assert got == expected
    assert "consult_host" not in seen  # consulting stays off in flow steps


def test_flow_run_and_resume_print_the_exposure_with_its_attempt(monkeypatch, capsys, tmp_path):
    # flow run prints the inert grant under its attempt; a resume reprints it marked
    # "(earlier run)", like the receipt line it belongs to.
    import uuid

    from garuda.flows.engine import StepResult
    from tests.test_flows import CONFIG, Fake, _block, _git, _plan
    from tests.test_runtime_cli import _main

    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    gy.user_path().write_text(gy.dump(CONFIG))

    async def plan(launch):
        result = await _plan(launch)
        SessionStore().update_meta(result.session_id, {"consult_exposure": INERT})
        return result

    async def failing(launch):
        return StepResult(str(uuid.uuid4()), False, "")

    monkeypatch.setattr("garuda.flows.launch.launch_step", Fake(path, {"plan": plan, "build": failing}))
    code, out = _main(monkeypatch, capsys, "flow", "run", "pbr", "-t", "ship it",
                      "--workspace", str(path))
    assert code == 3, out
    assert out.splitlines().count(f"[garuda] plan (attempt 1): {LINE}") == 1
    assert "build (attempt 1): consult" not in out
    flow_id = next(m["session_id"] for m in SessionStore().list_sessions() if m.get("flow"))

    async def build(launch):
        return StepResult(str(uuid.uuid4()), True, _block("patch", "x"))

    monkeypatch.setattr("garuda.flows.launch.launch_step", Fake(path, {"build": build}))
    code, out = _main(monkeypatch, capsys, "flow", "resume", flow_id)
    assert code == 0, out
    lines = out.splitlines()
    assert lines.count(f"[garuda] plan (attempt 1) (earlier run): {LINE}") == 1
    assert LINE not in "\n".join(x for x in lines if "(earlier run)" not in x)
    assert json.loads([line for line in lines if line.startswith("{")][-1]) == {
        "flow_session": flow_id, "state": "completed"}
