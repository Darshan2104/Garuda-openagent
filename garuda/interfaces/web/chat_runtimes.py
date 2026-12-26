"""Which external harnesses a dashboard chat can run on, and the check a start repeats.

The Chat page's model picker offers Garuda's own models (``/api/config``'s
``native_models``) and, under **Runtimes**, every ACP harness this machine has configured
(Claude Code, Codex, OpenCode, ...). Each harness row is read from what the dashboard
already holds, never from a credential file:

* installed and its version: the shared harness discovery the Runtimes page shows
  (:class:`~garuda.interfaces.web.discovery.DiscoveryMemo`);
* logged in: the recorded login check every page shows
  (:func:`~garuda.interfaces.web.providers.login_readings`), else discovery's own status
  reading. Nothing here runs a login check;
* models: the harness default, plus the model ids this machine knows for the harness — the
  user ``garuda.yaml``'s ``allowed_models`` and role models, and the models the agent itself
  offered at ``session/new`` on its latest recorded sessions — offered only on an adapter
  version where Garuda has proved it can select a model (``PROVEN_OPTIONS``);
* permissions: the dashboard's ceiling, then what the harness can honour (``readonly``
  needs a confinement image; a harness whose modes all decide for themselves needs ``auto``).

The browser's choice is never trusted: :func:`check_start` repeats every gate on the server
before a chat exists — the registry (unknown and disabled ids refused), discovery for launch,
a fresh login check (the one background admission runs), the model allow-list and the
adapter's proven options — and the run itself is ``run_acp_task``, the path ``garuda run
--runtime`` takes, which checks the agent's reported mode before every prompt.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: What the picker calls each shipped harness; any other id is shown as itself.
DISPLAY_NAMES = {
    "claude": "Claude Code", "codex": "Codex", "opencode": "OpenCode", "cursor": "Cursor Agent",
    "goose": "Goose", "pi": "Pi", "omp": "oh-my-pi",
}

#: Runtime ids are registry ids or project aliases: never a path or a command.
RUNTIME_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
#: A model id is the agent's own option value; bounded, printable, one token.
MODEL_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:/@\[\]-]{0,127}\Z")

#: How many recent sessions per harness are read for the models the agent offered.
OFFERED_SESSIONS = 5
MAX_MODELS = 24


class RuntimeNotReady(Exception):
    """A chat start refused before anything exists, with the CLI's own typed code
    (``harness.unknown``, ``harness.disabled``, ``harness.cli_missing``,
    ``harness.logged_out``, ``role.model_not_allowed``, ``role.options_unproven``,
    ``role.mode_exceeds_permissions``, ``workspace.readonly_unenforced``)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def display_name(runtime_id: str) -> str:
    return DISPLAY_NAMES.get(runtime_id, runtime_id)


def _rank(mode: str) -> int:
    from garuda.config.garuda_yaml import PERMISSIONS

    return PERMISSIONS.index(mode)


def model_option_proven(runtime_id: str, version: str | None) -> bool:
    """Whether Garuda can select a model on this exact adapter version."""
    from garuda.runtime.roles import PROVEN_OPTIONS

    return "model_id" in (PROVEN_OPTIONS.get((runtime_id, version or "")) or {})


def permission_fit(runtime_id: str, mode: str) -> str | None:
    """Why ``mode`` cannot run on ``runtime_id``, or ``None`` when it can.

    A preview of what the launch enforces (``run_acp_task`` checks the mode the agent
    reports before every prompt); the launch stays authoritative."""
    from garuda.runtime.roles import DEFAULT_MODES, MODE_AUTHORITY

    if mode == "readonly":
        from garuda.workspace.confined_acp import ConfinementRefused, required_confinement

        try:
            required_confinement(runtime_id, None)
        except ConfinementRefused as exc:
            return ("readonly runs an external harness in a Docker confinement image: "
                    + exc.message)
        except Exception as exc:  # an unreadable user garuda.yaml: not offered
            return f"readonly needs a confinement image; the user garuda.yaml is unreadable ({exc})"
        return None
    if mode in (DEFAULT_MODES.get(runtime_id) or {}):
        return None
    modes = MODE_AUTHORITY.get(runtime_id)
    if modes:
        needed = min(modes.values(), key=_rank)
        if _rank(needed) <= _rank(mode):
            return None
        return (f"every {display_name(runtime_id)} mode decides for itself what to ask, "
                f"which needs {needed} or looser")
    if mode == "yolo":
        return None
    return (f"Garuda does not know what {display_name(runtime_id)}'s modes allow, so only "
            "yolo can run it")


def _user_config() -> dict:
    from garuda.config.garuda_yaml import load_file, user_path

    try:
        return load_file(user_path()) or {}
    except Exception:
        return {}


def configured_models(runtime_id: str, config: dict | None = None) -> tuple[list[str], list[str] | None]:
    """``(models, allowed)``: role and ``allowed_models`` ids for the harness from the user
    ``garuda.yaml``, and its ``allowed_models`` (``None`` when unrestricted)."""
    config = _user_config() if config is None else config
    harness = (config.get("harnesses") or {}).get(runtime_id) or {}
    allowed = harness.get("allowed_models")
    allowed = [str(m) for m in allowed] if isinstance(allowed, list) else None
    found: list[str] = list(allowed or [])
    for role in (config.get("roles") or {}).values():
        if isinstance(role, dict) and role.get("harness") == runtime_id and role.get("model_id"):
            found.append(str(role["model_id"]))
    return found, allowed


def offered_models(metas: list[dict], runtime_id: str) -> list[str]:
    """The model values the agent itself offered at ``session/new`` on its latest recorded
    sessions (``acp_session.config_options``, bounded agent-reported names)."""
    out: list[str] = []
    seen = 0
    for meta in metas:
        model = meta.get("model")
        if not isinstance(model, str) or not (
                model == f"acp:{runtime_id}" or model.startswith(f"acp:{runtime_id}/")):
            continue
        offered = (meta.get("acp_session") or {}).get("config_options")
        if not isinstance(offered, list):
            continue
        seen += 1
        for option in offered:
            if isinstance(option, dict) and option.get("id") == "model":
                out.extend(str(v) for v in option.get("values") or [] if isinstance(v, str))
        if seen >= OFFERED_SESSIONS:
            break
    return out


def _models(runtime_id: str, version: str | None, metas: list[dict], config: dict) -> dict:
    configured, allowed = configured_models(runtime_id, config)
    proven = model_option_proven(runtime_id, version)
    ids: list[str] = []
    for model in configured + offered_models(metas, runtime_id):
        if model not in ids and MODEL_ID.match(model) and (allowed is None or model in allowed):
            ids.append(model)
    return {
        "choosable": proven,
        "models": ids[:MAX_MODELS] if proven else [],
        "note": None if proven else (
            f"{display_name(runtime_id)} {version or '(version unknown)'} runs its own default "
            "model: Garuda has not proved it can select a model on this adapter version"),
    }


def _login(reading: dict | None, discovered_auth: str | None) -> tuple[str, str]:
    """``(state, words)``: the recorded check when there is one, else discovery's reading."""
    state = (reading or {}).get("state") or "not_checked"
    if state == "not_checked" and discovered_auth in ("authenticated", "unauthenticated", "expired"):
        state = {"authenticated": "authenticated"}.get(discovered_auth, "logged_out")
    words = {"authenticated": "logged in", "logged_out": "logged out",
             "no_probe": "no login check", "not_checked": "login not checked yet",
             "failed": "login check failed", "timeout": "login check timed out",
             "unrecognized": "login check unrecognized",
             "cannot_tell": "login not checked"}.get(state, f"login {state}")
    return state, words


def _missing(entry) -> str:
    """``not installed (`agent` not found)``: the executable, not discovery's whole setup text."""
    for warning in entry.warnings:
        found = re.search(r"executable not found: ([^\s.;]+)", warning)
        if found:
            return f"not installed (`{found.group(1)}` not found)"
    return "not installed"


def runtime_options(ctx) -> dict[str, Any]:
    """The Runtimes group of the Chat page's model picker (``GET /api/chat/runtimes``)."""
    from garuda.interfaces.web import reads
    from garuda.interfaces.web.live import PERMISSION_RANK
    from garuda.interfaces.web.runtimes import login_checks, registry_from_context

    workspace = str(ctx.workspace)
    registry = registry_from_context(ctx.extra, workspace)
    found = ctx.discovery.get(registry)
    checks = login_checks(ctx.extra, workspace)
    live = ctx.live
    ceiling = live.max_permission if live is not None else "smart"
    modes = [name for name, rank in sorted(PERMISSION_RANK.items(), key=lambda x: x[1])
             if rank <= PERMISSION_RANK.get(ceiling, 1)]
    workspace_kind = live.workspace_kind if live is not None else "local"
    metas = ctx.store.list_sessions(limit=reads.MAX_LIMIT, unreadable=[])
    config = _user_config()
    rows = []
    for entry in found:
        if entry.kind != "acp":
            continue
        rid = entry.runtime_id
        auth = getattr(entry.auth, "value", entry.auth)
        login_state, login_words = _login(checks.get(rid), auth)
        row: dict[str, Any] = {
            "runtime_id": rid, "name": display_name(rid), "version": entry.version,
            "installed": bool(entry.available and entry.executable),
            "login": {**(checks.get(rid) or {}), "state": login_state, "words": login_words},
        }
        if rid in registry.disabled_ids:
            row.update(ready=False, code="harness.disabled",
                       reason="disabled in your settings.yaml (disabled_runtimes)")
        elif not row["installed"]:
            row.update(ready=False, code="harness.cli_missing", reason=_missing(entry))
        elif login_state == "logged_out" and (checks.get(rid) or {}).get("blocks_runs", True):
            row.update(ready=False, code="harness.logged_out",
                       reason="logged out: " + (entry.login_instructions or
                                                "log in with the harness's own CLI"))
        elif workspace_kind != "local":
            row.update(ready=False, code="role.workspace_unsupported",
                       reason=f"this dashboard confines chats to {workspace_kind}; an external "
                              "harness runs on the host")
        else:
            # An unknown, failed or timed-out login check is not a reason (the rule fallbacks
            # and background admission use): the start runs a fresh check and decides.
            row.update(ready=True, code=None, reason=None)
        row.update(_models(rid, entry.version, metas, config))
        row["permission_modes"] = [{"mode": mode, "reason": permission_fit(rid, mode)}
                                   for mode in modes]
        if row["ready"] and all(entry["reason"] for entry in row["permission_modes"]):
            # Nothing under this dashboard's ceiling can run it: say so before Start.
            looser = next((m for m in ("smart", "auto", "yolo")
                           if _rank(m) > _rank(ceiling) and permission_fit(rid, m) is None), None)
            row.update(ready=False, code="role.mode_exceeds_permissions",
                       reason=(f"needs permission {looser} or looser; this dashboard's ceiling "
                               f"is {ceiling} (garuda web --max-permission {looser})") if looser
                       else f"no permission under this dashboard's ceiling ({ceiling}) can run it")
        rows.append(row)
    rows.sort(key=lambda r: (not r["ready"], not r["installed"], r["name"].lower()))
    return {"runtimes": rows, "max_permission": ceiling, "workspace_kind": workspace_kind}


@dataclass(frozen=True)
class RuntimeChoice:
    runtime_id: str
    version: str | None
    model_id: str | None


def check_start(workspace: str, runtime: str, model_id: str | None, permission: str,
                *, workspace_kind: str = "local") -> RuntimeChoice:
    """Every gate a chat on ``runtime`` must pass, on the server, before it exists.

    Runs on a worker thread: discovery and the login check run subprocesses (no prompt)."""
    from garuda.acp.catalog import AcpUnavailableError
    from garuda.interfaces.role_execution import login_refusal
    from garuda.interfaces.runtime_cli import acp_launch_target, configured_catalog
    from garuda.runtime import RegistryError
    from garuda.runtime.protocol import RuntimeKind
    from garuda.runtime.roles import RolePlan, RoleRefused, acp_options, check_model_allowed, check_provable

    if workspace_kind != "local":
        raise RuntimeNotReady("role.workspace_unsupported",
                              f"this dashboard confines chats to {workspace_kind}; {runtime} "
                              "runs on the host, so it cannot run here")
    try:
        catalog = configured_catalog(workspace)
    except Exception as exc:  # unreadable or invalid runtime settings: refused, not a 500
        raise RuntimeNotReady("config.invalid", f"the runtime settings could not be read: {exc}") from exc
    try:
        resolved = catalog.registry.get(runtime)
    except RegistryError as exc:
        code = "harness.disabled" if "disabled" in str(exc) else "harness.unknown"
        raise RuntimeNotReady(code, str(exc)) from exc
    if resolved.kind is not RuntimeKind.ACP:
        raise RuntimeNotReady("harness.unknown",
                              f"{runtime!r} is Garuda's own loop: pick one of its models instead")
    try:
        manifest, record = acp_launch_target(catalog, runtime)
    except AcpUnavailableError as exc:
        raise RuntimeNotReady("harness.cli_missing", str(exc)) from exc
    except (RegistryError, ValueError) as exc:
        raise RuntimeNotReady("harness.unknown", str(exc)) from exc
    rid = manifest.runtime_id
    refusal = login_refusal(catalog, rid, None)
    if refusal is not None:
        raise RuntimeNotReady("harness.logged_out", refusal.split(": ", 1)[-1])
    if permission != "readonly":  # readonly is checked below, with its own typed code
        unfit = permission_fit(rid, permission)
        if unfit is not None:
            raise RuntimeNotReady("role.mode_exceeds_permissions",
                                  f"{display_name(rid)} cannot run at {permission}: {unfit}")
    plan = RolePlan(role="", runtime_id=rid, kind="acp", model_id=model_id,
                    permissions=None if permission == "readonly" else permission)
    try:
        if model_id is not None:
            from garuda.config.garuda_yaml import GarudaConfigError, load_effective

            try:
                effective = load_effective(workspace)
            except GarudaConfigError as exc:
                raise RuntimeNotReady(getattr(exc, "code", "config.invalid"), str(exc)) from exc
            check_model_allowed(effective.config if effective is not None else {},
                                catalog.registry, rid, model_id)
        if permission == "readonly":
            from garuda.workspace.confined_acp import ConfinementRefused, required_confinement

            try:
                required_confinement(rid, None)
            except ConfinementRefused as exc:
                raise RuntimeNotReady(exc.code, exc.message) from exc
            check_provable(plan)
        else:
            acp_options(plan, record.version, ceiling=permission)
    except RoleRefused as exc:
        raise RuntimeNotReady(exc.code, str(exc).split(": ", 1)[-1]) from exc
    check_workspace_free(workspace, permission)
    return RuntimeChoice(runtime_id=rid, version=record.version, model_id=model_id)


def check_workspace_free(workspace: str, permission: str) -> None:
    """Refuse (``WorkspaceBusy``, a 409) when the lease ``run_acp_task`` would take is held:
    a mutating run cannot share the workspace with another mutating holder (a native chat,
    a flow, a ``garuda run``), as ``LeaseStore.acquire`` decides. Read-only runs share.

    A probe, not a reservation: the run still takes the lease itself, and refuses then if
    another holder took the workspace in between."""
    from garuda.interfaces.web.live import WorkspaceBusy
    from garuda.workspace.lease import LeaseError, LeaseStore

    if permission == "readonly":
        return
    try:
        holders = LeaseStore().holders_of(workspace)
    except (LeaseError, OSError, ValueError) as exc:
        raise WorkspaceBusy(f"the workspace lease could not be read: {exc}") from exc
    for holder in holders:
        if holder.mode == "mutating":
            raise WorkspaceBusy(
                f"the workspace is held by session {holder.session_id} (another chat, flow "
                "or run is editing it); close it or wait for it to finish")
