"""Provider and limit cards for the dashboard (plan task F.2, #169).

One card per harness and per API provider. Everything is read from records Garuda already
holds — discovery, the cached login conclusions, the limit snapshots (E.2) and the usage
ledger (E.1) — and nothing is invented:

* a limit value carries its **source and observation time**; a harness whose source the
  usage-source spike did not prove for its exact version reads ``unknown``;
* an observation older than 60 seconds is shown as **stale** with its age, a version other
  than the one the source was proved for is flagged, a source that supplied no account id
  says so, and more than one account seen for a harness is called out;
* a limit **event** reads ``active`` while its reset is ahead, ``expired`` once past, and
  ``historical`` when no reset time was ever reported;
* observed use is labelled "through Garuda only": use outside Garuda draws on the same quota;
* **refresh** re-runs the documented status reads — the login check and, for a proved
  source, the read-only limit read. It cannot send a prompt.
"""

from __future__ import annotations

import time
from typing import Any

from garuda.observability.ledger import Ledger, cost_is_unknown
from garuda.observability.limits import (
    FALLBACK_TTL,
    PROVED_SOURCES,
    LimitStore,
    event_state,
    exact_version,
)

WINDOWS = {"5h": 5 * 3600, "7d": 7 * 86400, "30d": 30 * 86400}
THROUGH_GARUDA = "through Garuda only"
_TOKEN_KEYS = ("input_tokens", "output_tokens", "total_tokens")


def observed_use(records: list[dict], now: float) -> dict[str, Any]:
    out = {}
    for name, span in WINDOWS.items():
        recent = [r for r in records if now - span <= r.get("time", 0) <= now]
        native = [r for r in recent if r.get("kind") == "native_model_call"]
        deltas = [r for r in recent if r.get("kind") == "acp_usage_delta"]
        counted = native + deltas
        snapshots = [r for r in recent if r.get("kind") == "acp_usage_snapshot"]
        known = [r["cost_usd"] for r in counted if r.get("cost_usd") is not None]
        # A record with no token field is unknown, not zero: summing it as 0 printed
        # "0 tokens" for a window whose calls never reported a count.
        tokened = [r for r in counted if any(r.get(k) is not None for k in _TOKEN_KEYS)]
        out[name] = {
            "sessions": len({r.get("session_id") for r in counted + snapshots
                             if r.get("session_id")}),
            "native_calls": sum(r.get("calls", 1) for r in native),
            "acp_turns": len(deltas),
            # Adapter snapshots: running figures, never summed or counted as turns.
            "acp_reports": len(snapshots),
            "total_tokens": sum((r.get("total_tokens") or ((r.get("input_tokens") or 0)
                                                           + (r.get("output_tokens") or 0)))
                                for r in tokened) if tokened else None,
            "tokens_unknown_records": len(counted) - len(tokened),
            "cost_usd": round(sum(known), 8) if known else None,
            "cost_unknown_records": sum(cost_is_unknown(record) for record in counted),
        }
    return {"label": THROUGH_GARUDA, "windows": out}


def _limits_block(entry: dict, limits: LimitStore, ledger_events: list[dict], now: float) -> dict:
    harness = entry["runtime_id"]
    current_version = exact_version(entry.get("version"))
    proved = PROVED_SOURCES.get(harness)
    events = [{"state": event_state(e, now), "reset_at": e.get("reset_at"),
               "observed_at": e.get("time"), "limit_id": e.get("limit_id")} for e in ledger_events]
    block: dict[str, Any] = {"events": events, "windows": [], "status": "unknown",
                             "source": None, "observed_at": None, "age_seconds": None,
                             "notes": []}
    if proved is None:
        block["reason"] = "no documented non-interactive source for this harness"
        return block
    if current_version and current_version not in proved:
        block["notes"].append("version differs from the captured matrix "
                              f"({current_version}; proved for {', '.join(proved)})")
    observation = limits.latest(harness)
    if observation is None:
        block["reason"] = "no observation recorded yet; refresh to read it"
        return block
    age = max(0.0, now - observation.observed_at)
    block.update(
        source=observation.source, observed_at=observation.observed_at,
        age_seconds=round(age, 1), version=observation.harness_version,
        reached=observation.reached, reset_at=observation.reset_at,
        status="known" if age <= FALLBACK_TTL else "stale",
        windows=[{"name": w.name, "used_fraction": w.used_fraction, "resets_at": w.resets_at,
                  "window_minutes": w.window_minutes} for w in observation.windows])
    if observation.harness_version and current_version and \
            observation.harness_version != current_version:
        block["notes"].append(f"observed on {observation.harness_version}, now {current_version}")
    if not observation.account_digest:
        block["notes"].append("this source supplied no account id: it cannot bind a limit")
    accounts = sorted(p.name for p in limits.root.glob(f"profile-{harness}-*.json"))
    block["accounts_seen"] = len(accounts)
    if len(accounts) > 1:
        block["notes"].append("more than one account has been observed on this harness")
    return block


def _login_block(manifest, now: float) -> dict:
    from garuda.acp.login_probe import cached_login, cached_reason, for_dashboard

    # `blocks_runs: false`: no launch refuses on this reading (see `for_dashboard`).
    advice = {} if manifest.auth_probe is not None else {"blocks_runs": False}
    manifest = for_dashboard(manifest)
    cached = cached_login(manifest)
    if cached is None:
        return {"state": "not_checked", "checked_at": None, "age_seconds": None, **advice}
    state, at = cached
    return {"state": state.value, "checked_at": at or None,
            "age_seconds": round(max(0.0, now - at), 1) if at else None, **advice,
            **({"reason": reason} if (reason := cached_reason(manifest)) else {})}


def login_readings(manifests, *, now: float | None = None) -> dict[str, dict]:
    """One login reading per harness, the one every dashboard page shows, with its age.

    The Runtimes page used to show discovery's own status-command run (``catalog.discover``:
    unrecorded, untimed, every inconclusive answer folded into ``unknown``, and not run at
    all when the adapter binary is missing) while Providers and Setup showed the recorded
    login check (``acp.login_probe``) however old it was, so one machine read logged in on
    one page and logged out on the next. The recorded check is the authoritative reading:
    it keeps logged-out apart from failed/timeout/unrecognized, carries the time it was
    taken, and is what launch-time checks and Refresh record.

    A pure read: it runs nothing and writes nothing, on every page. Only the write-mode
    Refresh (:func:`refresh`) renews the record.
    """
    moment = time.time() if now is None else now
    return {manifest.runtime_id: _login_block(manifest, moment) for manifest in manifests}


def cards(entries: list[dict], manifests: dict, *, ledger: Ledger | None = None,
          limits: LimitStore | None = None, now: float | None = None) -> dict[str, Any]:
    """The harness cards (from ``entries``, the dashboard's health records) and API provider cards."""
    now = time.time() if now is None else now
    ledger = ledger or Ledger()
    limits = limits or LimitStore(ledger=ledger)
    records = list(ledger.records(since=now - max(WINDOWS.values()), until=now + 1))
    harness_cards = []
    for entry in entries:
        rid = entry["runtime_id"]
        mine = [r for r in records if r.get("harness") == rid]
        events = [r for r in records if r.get("kind") == "limit_event" and r.get("harness") == rid]
        manifest = manifests.get(rid)
        harness_cards.append({
            "kind": "harness", "id": rid, "runtime_kind": entry.get("kind"),
            "available": entry.get("available"), "version": entry.get("version"),
            "login": _login_block(manifest, now) if manifest is not None
            else {"state": "not_checked", "checked_at": None},
            # What Home's "Log in" needs (#1269): the documented command, or why there is none.
            "login_command": entry.get("login_command"),
            "unavailable_reason": entry.get("unavailable_reason"),
            "limits": _limits_block(entry, limits, events, now),
            "observed_use": observed_use(mine, now),
        })
    providers: dict[str, list[dict]] = {}
    for record in records:
        if record.get("kind") == "native_model_call" and record.get("model"):
            providers.setdefault(str(record["model"]).split("/", 1)[0], []).append(record)
    provider_cards = [{
        "kind": "api_provider", "id": name, "models": sorted({r["model"] for r in rs}),
        "rate_limits": {"status": "unknown",
                        "reason": "provider rate-limit headers are declared by LiteLLM but not "
                                  "recorded; shown only once observed"},
        "observed_use": observed_use(rs, now),
    } for name, rs in sorted(providers.items())]
    return {"generated_at": now, "harnesses": harness_cards, "providers": provider_cards}


def native_models(*, default_model: str | None = None,
                  env: dict[str, str] | None = None) -> dict[str, Any]:
    """Which models Garuda's own loop can call here, read before any network call.

    ``default`` is what a run or chat that names no model resolves to (``default_model``
    is the dashboard's own ``--model``, when it has one); ``aliases`` are the trusted
    ``models:`` entries of the global ``settings.yaml``. Each carries the credential
    reading of ``garuda.model.credentials`` — the rule ``ModelFactory`` refuses with — so
    the Chat page offers exactly what a start will accept. A profile's or project's own
    ``model_binding`` is not applied to ``default``; the start itself stays authoritative.
    Never reads a key's value, only whether its variable is set.
    """
    from garuda.config.routing import load_global_orchestration
    from garuda.model.config import ConfigError, resolve_model_bindings
    from garuda.model.credentials import credential_status, endpoint_label

    def row(spec, **extra) -> dict[str, Any]:
        status = credential_status(spec.model, api_base=spec.api_base, env=env)
        return {"model": spec.model, "endpoint": endpoint_label(spec.api_base),
                "credential": status.as_dict(), **extra}

    try:
        orch = load_global_orchestration()
    except ConfigError as exc:
        return {"default": None, "aliases": [], "error": str(exc)}
    binding = orch.model_bindings.get(orch.default_binding)
    if binding is None and len(orch.model_bindings) == 1:
        binding = next(iter(orch.model_bindings.values()))
    # `--web-model`, when set, is explicit like any named model: the built-in's own
    # string included. Unset, the default is what the bindings resolve to.
    explicit = default_model or None
    try:
        bindings, provenance = resolve_model_bindings(
            explicit_reasoning=explicit, no_collection=True, global_binding=binding,
            global_models=orch.models, env=env)
        default = row(bindings.reasoning, source=provenance["reasoning"].provenance.value)
    except ConfigError as exc:
        default = None
        error = str(exc)
    else:
        error = None
    aliases = [row(spec, id=name) for name, spec in orch.models.items()]
    return {"default": default, "aliases": aliases, "error": error}


def annotate_setup_logins(payload: dict[str, Any], checks: dict[str, dict]) -> dict[str, Any]:
    """Setup's view with each harness's login reading and when it was taken.

    Setup's diagnostics (``core.setup_view``) read the same recorded check but say only
    "logged in (last check)", so a reading days old looked current. Each harness login
    diagnostic gains ``checked_at``/``age_seconds`` from the reading, and ``logins`` lists
    every harness's reading, the same values the Runtimes and Providers pages show.
    """
    login_codes = ("harness.ok", "harness.logged_out", "harness.login_unknown")
    for diagnostic in payload.get("diagnostics") or []:
        if diagnostic.get("code") not in login_codes:
            continue
        message = str(diagnostic.get("message") or "")
        rid = diagnostic.get("runtime") or next(
            (r for r in sorted(checks, key=len, reverse=True) if message.startswith(r + " ")), None)
        if rid in checks:
            diagnostic["runtime"] = rid
            diagnostic["checked_at"] = checks[rid].get("checked_at")
            diagnostic["age_seconds"] = checks[rid].get("age_seconds")
    payload["logins"] = [{"runtime_id": rid, **reading} for rid, reading in sorted(checks.items())]
    return payload


def refresh(workspace: str, *, extra: dict | None = None, login_run=None,
            limit_refresh=None) -> dict[str, Any]:
    """Re-run the documented status reads (no prompt). Returns what was refreshed."""
    from garuda.acp import login_refresh
    from garuda.acp.limit_probe import refresh_codex
    from garuda.acp.login_probe import for_dashboard, probe_login
    from garuda.interfaces.web.runtimes import registry_from_context

    # The dashboard's own registry: the cards it refreshes are the cards it shows.
    registry = registry_from_context(extra or {}, workspace)
    store = LimitStore()
    done = {"login": [], "limits": []}
    for manifest in map(for_dashboard, registry.manifests):
        if manifest.auth_probe is not None:
            login_refresh.forget(manifest.auth_probe.argv)
        probe_login(manifest, cache_ttl=0, run=login_run)
        done["login"].append(manifest.runtime_id)
        if manifest.runtime_id in PROVED_SOURCES and manifest.auth_probe is not None \
                and manifest.auth_probe.argv:
            reader = limit_refresh or (lambda exe: refresh_codex(exe, store))
            if reader(manifest.auth_probe.argv[0]) is not None:
                done["limits"].append(manifest.runtime_id)
    return done
