"""The Connections page's data: one card per subscription or harness, and who uses it.

Composed from what the dashboard already reads: the shared discovery, the recorded login
checks and limits (``providers.py``), the manifests' login commands (``runtime_login.py``),
the configured roles and the session records. A pure read: no login check, prompt or vendor
command runs here, and no credential file is opened. What is not known says so and why.

``MANUAL`` and ``INSTALL`` are the vendors' own published steps, shown with a Copy button
and never run by Garuda. Read from the vendors' documentation and ``--help`` in December
2026 (Goose, Pi 1.12.0, Claude Code 2.1.356, Codex 0.171.0, OpenCode 2.3.2, omp 19.8.14).
"""

from __future__ import annotations

import shutil
from typing import Any

from garuda.interfaces.web.chat_runtimes import display_name

READY, SIGNED_OUT, UNKNOWN = "ready", "signed_out", "unknown"
NOT_INSTALLED, OFF = "not_installed", "off"

#: How to sign in or out where the vendor has no command the dashboard can run.
MANUAL: dict[str, dict[str, dict[str, str | None]]] = {
    "goose": {
        "login": {"text": "Goose is signed in from its own setup screen. Run this in a terminal "
                          "and choose Configure Providers.", "command": "goose configure"},
        "logout": {"text": "Goose has no sign-out command. To stop using an account, run this in "
                           "a terminal and choose another provider; to end the account's access, "
                           "sign out on that provider's website.", "command": "goose configure"},
    },
    "pi": {
        "login": {"text": "Pi signs in from inside its own app. Start it in a terminal, then "
                          "type /login and pick your subscription.", "command": "pi"},
        "logout": {"text": "Pi signs out from inside its own app. Start it in a terminal, then "
                           "type /logout.", "command": "pi"},
    },
}

#: The vendor's own install commands, as (what, command, the program it brings). The last one
#: brings the program Garuda starts. Shown only for a manifest that starts that program.
INSTALL: dict[str, tuple[tuple[str, str, str], ...]] = {
    "claude": (("Claude Code", "curl -fsSL https://claude.ai/install.sh | bash", "claude"),
               ("The connector Garuda talks to",
                "npm install -g @agentclientprotocol/claude-agent-acp@0.110.1", "claude-agent-acp")),
    "codex": (("Codex", "curl -fsSL https://chatgpt.com/codex/install.sh | sh", "codex"),
              ("The connector Garuda talks to",
               "npm install -g @agentclientprotocol/codex-acp@2.9.0", "codex-acp")),
    "cursor": (("Cursor Agent", "curl https://cursor.com/install -fsS | bash", "agent"),),
    "opencode": (("OpenCode", "curl -fsSL https://opencode.ai/v2/install | bash", "opencode"),),
    "goose": (("Goose", "curl -fsSL https://github.com/aaif-goose/goose/releases/download/"
               "stable/download_cli.sh | bash", "goose"),),
    "pi": (("Pi", "npm install -g @earendil-works/pi-coding-agent", "pi"),
           ("The connector Garuda talks to", "npm install -g pi-acp", "pi-acp")),
    "omp": (("oh-my-pi", "npm install -g @oh-my-pi/pi-coding-agent", "omp"),),
}

#: Shown under a card: what a login is not needed for.
NOTES = {"opencode": "OpenCode can also run without an account, on its free models."}


def _which(binary: str) -> str | None:
    from garuda.acp.catalog import _minimal_env

    return shutil.which(binary, path=_minimal_env().get("PATH"))


def install_steps(manifest) -> list[dict[str, Any]]:
    """The published install commands for the programs of ``manifest`` that are missing."""
    steps = INSTALL.get(manifest.runtime_id, ())
    if not steps or not manifest.command or manifest.command[0] != steps[-1][2]:
        return []
    return [{"what": what, "command": command, "program": program}
            for what, command, program in steps if _which(program) is None]


def _harness_of(spec: dict) -> set[str]:
    return {h for h in (spec.get("harness"), *(c.get("harness") for c in spec.get("fallback") or []))
            if isinstance(h, str)}


def active_runs(store, resolved=None) -> dict[str, list[dict[str, str]]]:
    """``{runtime_id: [{session_id, name}]}``: the unfinished work each harness is needed for.

    A session counts for the harness it runs on. A running flow also counts for every harness
    its configured roles use: its next step may need one no step is on right now."""
    from garuda.flows import packaged
    from garuda.runtime.session_state import ACTIVE_WORK, effective_state, is_crashed

    roles = resolved.config.get("roles", {}) if resolved else {}
    flows = packaged.available(resolved)
    out: dict[str, list[dict[str, str]]] = {}
    for meta in store.list_sessions(limit=None):
        state = effective_state(meta)
        if state.get("work") not in ACTIVE_WORK or is_crashed(state):
            continue
        used: set[str] = set()
        role = meta.get("role") if isinstance(meta.get("role"), dict) else {}
        segments = [s for s in meta.get("runtime_segments") or [] if isinstance(s, dict)]
        for value in (role.get("runtime_id"), segments[-1].get("runtime_id") if segments else None):
            if isinstance(value, str):
                used.add(value)
        flow = meta.get("flow") if meta.get("kind") == "flow" else None
        name = flow.get("name") if isinstance(flow, dict) else None
        if name in flows:
            for needed in packaged.required_roles(flows[name][0]):
                used |= _harness_of(roles.get(needed) or {})
        title = (f"the flow {name}" if name else
                 str(meta.get("name") or role.get("name") or meta["session_id"]))
        for runtime_id in used - {"native"}:
            out.setdefault(runtime_id, []).append({"session_id": meta["session_id"], "name": title})
    return out


def _state(entry: dict, login: dict, disabled: bool) -> tuple[str, str | None]:
    """The card's one state, and for an unknown one why it is not known."""
    if disabled:
        return OFF, None
    if not entry.get("available"):
        return NOT_INSTALLED, None
    state = login.get("state")
    if state == "authenticated":
        return READY, None
    if state == "logged_out":
        return SIGNED_OUT, None
    return UNKNOWN, {"no_probe": "no_check", "not_checked": "not_checked"}.get(state, "check_failed")


def _keys(native: dict) -> list[dict[str, Any]]:
    """One row per API key Garuda's own models need: its name and whether it is set. Never
    a value: ``credential_status`` reads only whether the variable exists."""
    rows: dict[tuple, dict[str, Any]] = {}
    for spec in [native.get("default"), *(native.get("aliases") or [])]:
        credential = (spec or {}).get("credential") or {}
        names = tuple(credential.get("key_env") or ())
        if not spec:
            continue
        key = (credential.get("state"), credential.get("via"), names or spec["model"])
        row = rows.setdefault(key, {"names": list(names), "state": credential.get("state"),
                                    "via": credential.get("via"),
                                    "provider": credential.get("provider"),
                                    "endpoint": spec.get("endpoint"), "models": []})
        if spec["model"] not in row["models"]:
            row["models"].append(spec["model"])
    return list(rows.values())


def connections(ctx) -> dict[str, Any]:
    """``GET /api/connections``."""
    from garuda.core.setup_view import configuration
    from garuda.interfaces.onboarding import _config_diagnostics
    from garuda.interfaces.web import providers
    from garuda.interfaces.web.runtime_login import command_for, command_text
    from garuda.interfaces.web.runtimes import (
        list_runtimes,
        registry_from_context,
        unavailable_reason,
    )

    workspace = str(ctx.workspace)
    registry = registry_from_context(ctx.extra, workspace)
    manifests = {m.runtime_id: m for m in registry.manifests}
    entries = {e["runtime_id"]: e for e in list_runtimes(registry=registry, memo=ctx.discovery)}
    cards = {c["id"]: c for c in providers.cards(list(entries.values()), manifests)["harnesses"]}
    problems, resolved = _config_diagnostics(workspace)
    roles = configuration(resolved)["roles"]
    active = active_runs(ctx.store, resolved)
    rows = []
    for rid, manifest in manifests.items():
        if manifest.kind.value == "native":
            continue
        entry, login = entries.get(rid) or {}, cards.get(rid, {}).get("login") or {}
        disabled = rid in registry.disabled_ids
        state, why = _state(entry, login, disabled)
        commands = {action: None if disabled else command_text(command_for(manifest, action))
                    for action in ("login", "logout", "device-login")}
        # The login command may be there while the connector Garuda starts is not.
        program = (command_for(manifest, "login") or manifest.command or ("",))[0]
        guide = MANUAL.get(rid, {}) if manifest.command and \
            manifest.command[0] == INSTALL.get(rid, (("", "", None),))[-1][2] else {}
        own = manifest.login.instructions or None
        rows.append({
            "id": rid, "name": display_name(rid), "version": entry.get("version"),
            "state": state, "why": why, "login": login,
            "commands": commands, "can_log_in": bool(commands["login"] and _which(program)),
            "manual": {action: None if commands[action] else guide.get(action)
                       or ({"text": own, "command": None} if action == "login" and own else None)
                       for action in ("login", "logout")},
            "missing": unavailable_reason(entry, manifest) if entry else None,
            "install": install_steps(manifest) if state == NOT_INSTALLED else [],
            "setup": manifest.setup or None,
            "limits": cards.get(rid, {}).get("limits"),
            "roles": [r["role"] for r in roles if r["harness"] == rid],
            "fallback_roles": [r["role"] for r in roles if r["harness"] != rid
                               and any(f["harness"] == rid for f in r["fallback"])],
            "active": active.get(rid, []), "note": NOTES.get(rid),
        })
    native = providers.native_models(default_model=ctx.live.default_model if ctx.live else None)
    return {"connections": rows, "keys": _keys(native), "keys_error": native.get("error"),
            "roles": roles, "config_error": next((d.message for d in problems
                                                  if d.level == "error"), None),
            "can_write": bool(ctx.allow_run)}


def in_use(ctx, runtime_id: str) -> list[dict[str, str]]:
    """The unfinished work a logout of ``runtime_id`` would break (:func:`active_runs`)."""
    from garuda.interfaces.onboarding import _config_diagnostics

    return active_runs(ctx.store, _config_diagnostics(str(ctx.workspace))[1]).get(runtime_id, [])
