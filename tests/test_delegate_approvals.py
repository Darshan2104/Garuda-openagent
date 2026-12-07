"""A delegate worker's approval policy: ACP tool kind ``fetch`` only, recorded.

Unit tests drive ``ApprovalBroker.allow_kinds`` and the launcher's keywords;
the end-to-end tests run ``run_acp_task`` against ``garuda.acp.fake_agent``
asking for one permission of a given kind (no model).
"""

import asyncio
import uuid

import pytest

from garuda.acp.broker import ApprovalBroker, Decision
from garuda.core.approval_outcome import approval_summary
from garuda.core.permissions import PermissionEngine
from garuda.core.sessions import SessionStore


def _call(kind):
    return {"toolCallId": "c1", "title": "WebFetch https://example.org", "kind": kind}


def _approvals(session_id):
    meta = SessionStore().load_meta(session_id)
    return meta, [v for k, v in meta.items() if k.startswith("approval:")]


def test_the_kind_policy_allows_only_its_kinds_and_records_each_decision():
    store = SessionStore()
    store.begin("s1", task="t", model="m", agent="a", workspace=".")
    decide = ApprovalBroker(PermissionEngine(), store=store).allow_kinds(
        ("fetch",), session_id="s1", runtime_id="claude")
    allowed = decide("WebFetch [acp]", _call("fetch"))
    assert allowed and allowed.tool_kind == "fetch" and allowed.reason == "kind-policy"
    for kind in ("execute", "edit", "delete", "move", "read", "search", "other", "switch_mode",
                 None, "FETCH"):
        assert decide("x", _call(kind)) is None
    _meta, (record,) = _approvals("s1")
    assert record["outcome"] == "allow" and record["via"] == "kind_policy"
    assert record["decided_by"] == "delegate_policy" and record["tool_kind"] == "fetch"
    assert record["pattern"] is None and record["command"] is None


def test_the_kind_policy_allows_nothing_it_cannot_record_or_after_cancellation():
    class Store:
        def update_meta(self, *_a, **_k):
            raise OSError("disk full")

    unrecorded = ApprovalBroker(PermissionEngine(), store=Store()).allow_kinds(
        ("fetch",), session_id="s", runtime_id="claude")
    assert unrecorded("x", _call("fetch")) is None
    unbound = ApprovalBroker(PermissionEngine(), store=None).allow_kinds(
        ("fetch",), session_id="s", runtime_id="claude")
    assert unbound("x", _call("fetch")) is None
    broker = ApprovalBroker(PermissionEngine(), store=SessionStore())
    broker._cancelled_reason = "turn cancelled"
    assert broker.allow_kinds(("fetch",), session_id="s", runtime_id="claude")(
        "x", _call("fetch")) is None


def test_a_decision_reports_the_allow_list_by_default():
    decision = Decision(True, "apr-1")
    assert (decision.tool_kind, decision.reason) == ("execute", "allow-list")


def _plan(runtime_id="claude", **fields):
    from garuda.runtime.roles import RolePlan

    return RolePlan(role="researcher", runtime_id=runtime_id, kind="acp", permissions="smart",
                    **fields)


@pytest.mark.parametrize("approve, mode, passed", [
    ((), None, False), (("fetch",), "default", True), ((), "default", False)])
async def test_the_launcher_passes_the_kinds_and_mode_only_for_a_delegate_session(
        monkeypatch, tmp_path, approve, mode, passed):
    from garuda.flows.engine import StepLaunch
    from garuda.flows.launch import launch_step
    from garuda.interfaces import runtime_cli

    seen = {}

    async def fake_run(task, **kwargs):
        seen.update(kwargs)
        return {"session_id": kwargs["session_id"], "status": "completed", "reply": "ok"}

    monkeypatch.setattr(runtime_cli, "run_acp_task", fake_run)
    plan = _plan(harness_mode="acceptEdits")
    await launch_step(StepLaunch(flow_session="f", step_id="research:r1-a", role="researcher",
                                 role_plan=plan, prompt="p", workspace=str(tmp_path),
                                 capability=None, attempt=1, no_edits=False,
                                 store=SessionStore(), approve_kinds=approve,
                                 harness_mode=mode))
    assert ("approvals_allow_kinds" in seen) is passed
    if passed:
        assert seen["approvals_allow_kinds"] == ("fetch",)
    assert seen["role_plan"].harness_mode == (mode or "acceptEdits")
    assert seen["no_edits"] is False


def test_the_forced_mode_is_within_a_smart_role_and_needs_no_more_than_readonly():
    from dataclasses import replace

    from garuda.flows import delegate
    from garuda.runtime.roles import acp_options, harness_mode, required_authority

    for runtime, version in (("claude", "0.110.1"), ("codex", "2.9.0")):
        forced = replace(_plan(runtime), harness_mode=delegate.FORCED_MODES[runtime])
        assert harness_mode(forced) == delegate.FORCED_MODES[runtime]
        assert required_authority(forced) == "readonly"
        assert acp_options(forced, version)["mode"] == delegate.FORCED_MODES[runtime]


# --- end to end against the fake agent ------------------------------------------------------


def _install(tmp_path, monkeypatch, kind):
    from tests.test_runtime_cli import _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="success", approval_kind=kind)
    _trusted_settings(tmp_path, monkeypatch)


async def _run(tmp_path, **kwargs):
    """The session id and the run's status (``None`` when the turn raised)."""
    from garuda.acp.protocol import AcpError
    from garuda.interfaces.runtime_cli import run_acp_task

    work = tmp_path / "scratch"
    work.mkdir()
    session_id = str(uuid.uuid4())
    try:
        summary = await asyncio.wait_for(run_acp_task(
            "research it", runtime_id="fakeacp", workspace=str(work), emit=lambda *_a: None,
            session_id=session_id, **kwargs), 90)
    except AcpError:
        return session_id, None
    return session_id, summary["status"]


async def test_a_fetch_ask_is_approved_and_recorded_with_the_kind_policy(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "fetch")
    session_id, status = await _run(tmp_path, approvals_allow_kinds=("fetch",))
    assert status == "completed"
    meta, (record,) = _approvals(session_id)
    assert record["outcome"] == "allow" and record["decided_by"] == "delegate_policy"
    assert record["via"] == "kind_policy" and record["tool_kind"] == "fetch"
    assert approval_summary(meta)["allowed"] == 1


@pytest.mark.parametrize("kind, kinds", [
    ("fetch", ()),             # every other caller: no policy, denied as before
    ("execute", ("fetch",)),   # only the listed kinds
    ("edit", ("fetch",)),
    ("read", ("fetch",)),
])
async def test_anything_else_is_denied_as_before(tmp_path, monkeypatch, kind, kinds):
    _install(tmp_path, monkeypatch, kind)
    session_id, status = await _run(tmp_path,
                                    **({"approvals_allow_kinds": kinds} if kinds else {}))
    assert status != "completed"
    meta, (record,) = _approvals(session_id)
    assert record["outcome"] == "deny" and "decided_by" not in record
    assert approval_summary(meta)["denied"] == 1
