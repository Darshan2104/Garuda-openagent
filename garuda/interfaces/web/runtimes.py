"""Dashboard runtime controls backing store (P1.7, issue #38).

Pure functions over a session store and parsed manifests — the route layer
stays thin, and every shape here is what the UI renders directly. Reads never
mutate; the two mutating calls (prepare, recover-run) are gated on write mode
by the routes. Nothing is invented: unavailable runtimes, unknown versions,
and unknown quotas render as such.
"""

from __future__ import annotations

import re
from typing import Any

from garuda.acp.catalog import discover, health_of, load_trusted_disabled
from garuda.runtime import RegistryError
from garuda.runtime.recovery import recover, report_to_dict
from garuda.runtime.registry import RuntimeRegistry, parse_global_manifests
from garuda.workspace.diff import session_delta


def manifests_from_extra(extra: dict, workspace: str = ".") -> list[dict]:
    """Compatibility helper for callers that explicitly provide manifests.

    Keep legacy callers on the trusted global settings path; dashboard routes
    use :func:`registry_from_context` directly so aliases and disablement are
    enforced as well.
    """
    raw = extra.get("manifests")
    if raw is None:
        from garuda.acp.catalog import load_trusted_runtime_settings
        from garuda.interfaces.runtime_cli import load_configured_manifest_dicts

        return load_configured_manifest_dicts(load_trusted_runtime_settings())
    if not isinstance(raw, list):
        raise ValueError("context manifests must be a list of manifest dicts")
    return raw


def registry_from_context(extra: dict | None = None, workspace: str = ".") -> RuntimeRegistry:
    """Resolve dashboard runtimes through the trusted product registry.

    An explicit ``manifests`` list remains a deterministic test seam. The
    production dashboard has no such override and therefore reads the same
    global settings/project aliases as the CLI and SDK.
    """
    extra = extra or {}
    raw = extra.get("manifests")
    if raw is None:
        from garuda.interfaces.runtime_cli import configured_registry

        return configured_registry(workspace)
    if not isinstance(raw, list):
        raise ValueError("context manifests must be a list of manifest dicts")
    return RuntimeRegistry(
        parse_global_manifests(raw, source="dashboard runtimes"),
        disabled=load_trusted_disabled(),
    )


def _discovered(registry: RuntimeRegistry):
    return discover(registry.manifests, disabled=registry.disabled_ids)


def _require_target(registry: RuntimeRegistry, target_id: str):
    """Resolve and availability-check a handoff target before any mutation."""
    target = registry.get(target_id)
    if target.kind.value == "native":
        return target
    found = {entry.runtime_id: entry for entry in _discovered(registry)}
    entry = found.get(target.runtime_id)
    if entry is None or not entry.available:
        detail = "; ".join(entry.warnings) if entry else "not discovered"
        raise RegistryError(f"runtime {target_id!r} is unavailable: {detail}")
    return target


def list_runtimes(
    manifest_dicts: list[dict] | None = None, *, workspace: str = ".", extra: dict | None = None,
    memo=None, registry: RuntimeRegistry | None = None,
) -> list[dict[str, Any]]:
    context = extra or (
        {"manifests": manifest_dicts} if manifest_dicts is not None else {}
    )
    if registry is None:
        registry = registry_from_context(context, workspace)
    # `memo` (the dashboard's DiscoveryMemo) shares one discovery between pages.
    found = memo.get(registry) if memo is not None else _discovered(registry)
    return [health_of(entry) for entry in found]


NOT_CHECKED = {"state": "not_checked", "checked_at": None, "age_seconds": None}


def login_checks(extra: dict | None, workspace: str = ".") -> dict[str, dict]:
    """The one login reading per harness that every page shows, read only (see
    :func:`garuda.interfaces.web.providers.login_readings`)."""
    from garuda.interfaces.web.providers import login_readings

    return login_readings(registry_from_context(extra or {}, workspace).manifests)


def with_login_checks(entries: list[dict], checks: dict[str, dict]) -> list[dict]:
    """``entries`` with each harness's ``login_check``. Discovery's own ``auth`` stays in the
    record for API compatibility; it is an unrecorded, untimed second probe and no page
    shows it."""
    for entry in entries:
        entry["login_check"] = checks.get(entry["runtime_id"], dict(NOT_CHECKED))
    return entries


_NOT_FOUND = re.compile(r"executable not found: (\S+?)\.?(?:\s|$)")


def unavailable_reason(entry: dict, manifest) -> str | None:
    """Why an unavailable runtime is unavailable, in a few words for its row.

    Health is about the executable Garuda *launches*; the login probe runs a different one
    for an adapter-backed harness (``claude-agent-acp`` launches, ``claude auth status``
    probes), so a harness can read logged in and unavailable at once. Naming the missing
    adapter says which one to install."""
    if entry.get("available"):
        return None
    warnings = [str(w) for w in entry.get("warnings") or []]
    if manifest is None:
        return "no manifest configured"
    if any(w == "disabled by user configuration" for w in warnings):
        return "disabled in global settings"
    for warning in warnings:
        match = _NOT_FOUND.search(warning)
        if match:
            binary = match.group(1)
            login_binaries = {argv[0] for argv in (
                manifest.login.argv, manifest.login.logout_argv,
                manifest.auth_probe.argv if manifest.auth_probe is not None else None) if argv}
            if login_binaries and binary not in login_binaries:
                return f"adapter not found: {binary}"
            return f"not found on PATH: {binary}"
    return warnings[-1] if warnings else "unavailable"


def with_login_actions(entries: list[dict], registry: RuntimeRegistry) -> list[dict]:
    """``entries`` with what the Runtimes row offers: the manifest's documented login and
    logout commands (``None`` when it documents none — the row shows ``login.instructions``
    instead; and ``None`` for a runtime disabled in global settings, which the dashboard
    neither launches nor logs in to) and, for an unavailable runtime, ``unavailable_reason``.
    Additive fields only."""
    from garuda.interfaces.web.runtime_login import command_for, command_text

    manifests = {m.runtime_id: m for m in registry.manifests}
    disabled = registry.disabled_ids
    for entry in entries:
        manifest = manifests.get(entry["runtime_id"])
        if entry["runtime_id"] in disabled:
            entry["login_command"] = entry["logout_command"] = None  # no buttons
            entry["device_login_command"] = None
            entry["unavailable_reason"] = unavailable_reason(entry, manifest)
            continue
        entry["login_command"] = command_text(command_for(manifest, "login")) if manifest else None
        entry["logout_command"] = command_text(command_for(manifest, "logout")) if manifest else None
        entry["device_login_command"] = (command_text(command_for(manifest, "device-login"))
                                         if manifest else None)
        entry["unavailable_reason"] = unavailable_reason(entry, manifest)
    return entries


def _login_guidance(runtime_id: str, check: dict, guidance: list[str],
                    instructions: str | None) -> list[str]:
    """``describe_auth`` lines with the login line taken from the recorded check, so the
    detail card cannot contradict the AUTH column beside it."""
    state = check.get("state")
    head = {"authenticated": "logged in", "logged_out": "logged out",
            "not_checked": "login not checked yet"}.get(state, f"login state {state}")
    lines = [f"{runtime_id}: {head} (recorded check)"]
    if state != "authenticated" and instructions:
        lines.append(f"  to log in: {instructions}")
    return lines + [line for line in guidance[1:] if not line.startswith("  to log in:")]


def inspect_runtime(
    manifest_dicts: list[dict] | None, runtime_id: str, *, workspace: str = ".", extra: dict | None = None,
    memo=None, checks: dict[str, dict] | None = None,
) -> dict[str, Any] | None:
    context = extra or (
        {"manifests": manifest_dicts} if manifest_dicts is not None else {}
    )
    registry = registry_from_context(context, workspace)
    # The shared discovery when there is one; otherwise probe only the runtime named.
    shared = memo.peek(registry) if memo is not None else None
    if shared is None:
        shared = discover([m for m in registry.manifests if m.runtime_id == runtime_id],
                          disabled=registry.disabled_ids)
    found = {entry.runtime_id: entry for entry in shared}
    entry = found.get(runtime_id)
    if entry is None:
        return None
    record = health_of(entry)
    record["auth_guidance"] = entry.describe_auth()
    if checks is not None:
        record["login_check"] = checks.get(runtime_id, dict(NOT_CHECKED))
        record["auth_guidance"] = _login_guidance(runtime_id, record["login_check"],
                                                  record["auth_guidance"], entry.login_instructions)
    return record


def handoff_preview(
    store, session_id: str, target_id: str, *, registry: RuntimeRegistry | None = None
) -> dict[str, Any]:
    """Read-only switch preview. Never mutates the session."""
    if registry is not None:
        _require_target(registry, target_id)
    unified = store.load_unified(session_id)
    return {
        "session_id": session_id,
        "target_runtime": target_id,
        "source_runtime": unified.active.runtime_id,
        "native_session_id": unified.active.native_session_id,
        "handoff_state": unified.handoff.get("state", "none"),
        "task": unified.legacy.get("task", ""),
        "requires_confirm": True,
    }


def handoff_prepare(
    store,
    session_id: str,
    target_id: str,
    *,
    pack_manager=None,
    registry: RuntimeRegistry | None = None,
) -> dict[str, Any]:
    """Compile the handoff package and record it prepared. Write-mode only."""
    from garuda.context.pack import compile_handoff
    from garuda.context.state_card import WorkingState

    if registry is not None:
        _require_target(registry, target_id)
    unified = store.load_unified(session_id)
    state = WorkingState(task=unified.legacy.get("task", session_id))
    doc, body = compile_handoff(
        state,
        source_runtime=unified.active.runtime_id,
        session_id=session_id,
        native_session_id=unified.active.native_session_id or "",
    )
    if pack_manager is None:
        from garuda.context.pack import ContextPackManager

        pack_manager = ContextPackManager(store.session_dir(session_id))
    pack_manager.write_handoff(doc, body)
    store.record_handoff(session_id, state="prepared", attempts=1, target_runtime=target_id)
    return {
        "session_id": session_id,
        "target_runtime": target_id,
        "handoff_state": "prepared",
        "handoff_file": str(pack_manager.handoff_path),
    }


def diff_timeline(store, session_id: str) -> dict[str, Any]:
    """Baseline plus authoritative delta for the session workspace.

    Reads the baseline the session recorded at start — never a fresh
    capture, which could not distinguish pre-existing dirt from agent work.
    Sessions without a recorded baseline report that explicitly with an
    empty file list rather than an invented one.
    """
    meta = store.load_meta(session_id)
    workspace = meta.get("workspace", ".")
    baseline_data = meta.get("baseline") or {}
    from garuda.workspace.diff import Baseline

    if not baseline_data:
        return {
            "session_id": session_id,
            "baseline_commit": "",
            "baseline_recorded": False,
            "files": [],
            "note": "no baseline recorded for this session",
        }
    baseline = Baseline.from_dict(baseline_data)
    delta = session_delta(baseline, workspace)
    return {
        "session_id": session_id,
        "baseline_commit": delta.baseline_commit,
        "baseline_recorded": True,
        "files": [
            {"path": f.path, "kind": f.kind, "preexisting": f.preexisting}
            for f in delta.files
        ],
    }


def recover_report(store, session_id: str, *, run: bool = False) -> dict[str, Any]:
    """Classify (read-only) or recover (write-mode) a session."""
    from garuda.runtime.recovery import RecoveryError, classify

    if not (store.session_dir(session_id) / "meta.json").exists():
        return {"session_id": session_id, "error": f"No session {session_id!r}."}
    if run:
        try:
            return report_to_dict(recover(store, session_id))
        except (RecoveryError, OSError, ValueError) as exc:
            # A missing or unreadable session is refused the way the read-only
            # preview below refuses it, not raised as a 500.
            return {"session_id": session_id, "error": str(exc)}
    try:
        return report_to_dict(classify(store, session_id))
    except RecoveryError as exc:
        return {"session_id": session_id, "error": str(exc)}
