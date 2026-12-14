"""Dashboard starts of editing delegate flows locked to their copies (#1183).

With ``approvals.confined_copies: true`` the flow authority binds the setting into the
start's digest (turning it off after a preview refuses the start), refuses with the
engine's own ``flow.copy_confinement_unavailable`` on a host without Landlock or
unprivileged user namespaces (or with a harness state directory overlapping the
workspace), and a
forged progress record no longer quarantines a dashboard start. The gateway tests
run the real HTTP routes, gateway, flow service and engine with the scripted owned
launcher of tests/test_web_flow_delegate_edit.py.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from garuda.flows import engine
from garuda.flows.engine import StepResult
from garuda.runtime import copy_confinement as cc
from tests.test_flow_delegate_edit import _files
from tests.test_web_flow_delegate import claude_cli  # noqa: F401 - autouse: a stub claude CLI on PATH
from tests.test_web_flow_delegate_edit import (
    STEP,
    Owned,
    _block,
    _closure,
    _config,
    _done,
    _install,
    _journal,
    _preview,
    _progress,
    _start,
    _started,
    _table,
    _write,
)
from tests.test_web_flow_delegate_edit import dashboard as _dashboard_fixture
from tests.test_web_flow_starts import _body

dashboard = _dashboard_fixture

confinable = pytest.mark.skipif(
    cc.unavailable_reason() is not None,
    reason="copy confinement needs Linux Landlock and unprivileged user namespaces")


FIX = ("Run the dashboard on a Linux host with Landlock and unprivileged user namespaces, "
       "keep the sessions root and the workspace apart from every harness state directory, "
       "or set approvals.confined_copies: false in your user garuda.yaml.")


def _confined(on=True, **kwargs):
    config = _config(**kwargs)
    config["approvals"]["confined_copies"] = on
    return config


@confinable
async def test_the_authority_binds_the_setting_into_the_start(dashboard):
    ctx = dashboard
    _write(_config())
    without = _body(await _preview(ctx))["authority"]
    assert "confined_copies" not in without["envelope"]["flow"]
    _write(_confined(False))
    off = _body(await _preview(ctx))["authority"]
    assert off["envelope"] == without["envelope"] and off["digest"] == without["digest"]
    _write(_confined())
    preview = _body(await _preview(ctx))
    authority = preview["authority"]
    assert authority["can_start"], authority["diagnostics"]
    assert authority["envelope"]["flow"]["confined_copies"] is True
    assert authority["digest"] != without["digest"]
    # Turned off after the preview: the authority changed, so the start refuses.
    _write(_confined(False))
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == "starter.preview_changed"
    assert ctx.store.list_sessions() == []


async def test_a_host_without_landlock_refuses_the_dashboard_start(dashboard, monkeypatch):
    """The same typed refusal as the engine's, on the Flows page, the preview and the
    start (here simulated; on macOS, or a kernel without Landlock, this host's own)."""
    ctx = dashboard
    reason = "this host (Darwin) has no Landlock"
    monkeypatch.setattr(cc, "unavailable_reason", lambda: reason)
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_confined())
    preview = _body(await _preview(ctx))
    authority = preview["authority"]
    assert authority["can_start"] is False
    rows = [row for row in authority["diagnostics"] if row["code"] == cc.UNAVAILABLE]
    assert rows == [{"code": cc.UNAVAILABLE,
                     "message": f"Step {STEP} is a delegate step with mode: edit: "
                                f"{cc.refusal_message(reason)}.",
                     "fix": FIX,
                     "level": "error"}]
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == cc.UNAVAILABLE
    assert launcher.launches == [] and ctx.store.list_sessions() == []
    # With the setting off nothing about this refusal remains.
    _write(_config())
    assert cc.UNAVAILABLE not in {
        row["code"] for row in _body(await _preview(ctx))["authority"]["diagnostics"]}


async def test_a_state_directory_overlapping_the_workspace_refuses_the_dashboard_start(
        dashboard, monkeypatch):
    """Review of #1187: the authority, like the engine, refuses a harness state
    directory inside the workspace (``HOME`` is the workspace), on any host."""
    ctx = dashboard
    workspace = ctx.workspaces[0]
    monkeypatch.setattr(cc, "unavailable_reason", lambda: None)
    launcher = Owned({})
    _install(monkeypatch, launcher)
    _write(_confined())
    (Path(workspace) / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(workspace))
    preview = _body(await _preview(ctx))
    authority = preview["authority"]
    assert authority["can_start"] is False
    rows = [row for row in authority["diagnostics"] if row["code"] == cc.UNAVAILABLE]
    assert len(rows) == 1 and "overlaps" in rows[0]["message"] and rows[0]["fix"] == FIX
    _operation, response = await _start(ctx, preview)
    assert response.status == 409, _body(response)
    assert _body(response)["error"]["code"] == cc.UNAVAILABLE
    assert launcher.launches == [] and ctx.store.list_sessions() == []


@confinable
async def test_a_forged_copy_row_no_longer_quarantines_a_dashboard_start(dashboard, monkeypatch):
    """The DoS of #1183's comment, from the dashboard: a forged ``copy`` row naming the
    forger's copy for its sibling's label. With the setting on no session can write the
    progress file, and the binding reads Garuda's memory: written by a process outside
    any session, the row is ignored and the start completes, combined once."""
    ctx = dashboard
    workspace = ctx.workspaces[0]
    forged = asyncio.Event()

    async def forger(launch, session):
        (Path(launch.workspace) / "src/web/b.py").write_text("b = 2\n")
        progress = (engine.flow_dir(ctx.store, launch.flow_session) / "progress"
                    / f"{STEP}-1.delegate.jsonl")
        with progress.open("a") as handle:
            handle.write(json.dumps({"event": "copy", "attempt": 1, "label": "r1-api",
                                     "dir": Path(launch.workspace).parent.name}) + "\n")
        forged.set()
        return StepResult(session, True, _block("notes", "web"), _closure(launch, session))

    async def sibling(launch, session):
        await asyncio.wait_for(forged.wait(), 30)
        (Path(launch.workspace) / "src/api/new.py").write_text("n = 1\n")
        return StepResult(session, True, _block("notes", "api"), _closure(launch, session))

    launcher = Owned(_table(**{f"{STEP}:r1-web": forger, f"{STEP}:r1-api": sibling}))
    operation_id = await _started(ctx, monkeypatch, launcher, _confined())
    done = await _done(ctx, operation_id)
    assert done["status"] == "terminal" and done["outcome"] == "completed", done
    flow_id = done["session_id"]
    files = _files(workspace)
    assert files["src/api/new.py"] == "n = 1\n" and files["src/web/b.py"] == "b = 2\n"
    assert [r["status"] for r in _progress(ctx.store, flow_id) if r["event"] == "combine"] == [
        "applying", "applied"]
    assert _journal(ctx.store, flow_id) == [("intent", STEP, 1), ("receipt", STEP, 1),
                                            ("intent", "review", 1), ("receipt", "review", 1)]
    build, _review = engine.receipts(ctx.store, flow_id)
    assert build["confined_copies"] is True
    assert all(launch.confine is not None for launch in launcher.launches
               if launch.step_id != "review")
