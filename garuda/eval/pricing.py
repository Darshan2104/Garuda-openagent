"""A versioned, in-repo snapshot of model prices.

Benchmark economics have to be reproducible: the same trajectory must price the
same way next month as it does today, on any machine, offline. litellm's table is
not that and was never meant to be. It is **fetched over the network from GitHub
at import time** (unless ``LITELLM_LOCAL_MODEL_COST_MAP`` is set), it is edited
continuously upstream, and a version bump can add, remove, or re-rate a model
with no change on this side. A cost figure that moves on its own is not a
measurement, and a test that asserts on one is not a test.

So pricing resolves against the snapshot below before it ever asks litellm.
litellm stays as the last-resort estimate for models the snapshot does not name —
useful, but pinned to its *bundled* table (see ``costs``) so at worst it is a
function of the installed version rather than of the network.

Updating: edit the rates, bump :data:`SNAPSHOT_VERSION`, and note where the
numbers came from. Deliberately manual — a price change should appear in a diff
and be reviewed like any other change to how results are computed.
"""

from __future__ import annotations

from collections.abc import Iterable

# Bump on every rate change. Exported into ATIF metrics so a cost figure can be
# traced back to the table that produced it.
SNAPSHOT_VERSION = "2026-07-31"

# A key matches the whole model name or its trailing "/"-separated segments,
# longest match winning — the same convention as ``GARUDA_TOKEN_PRICES`` — so
# "minimax-m2.5" covers "openrouter/minimax/minimax-m2.5" without enumerating
# every provider prefix. It does not cover a variant such as
# "gemini-2.5-flash-lite" under "gemini-2.5-flash": variants are priced
# differently, and an unnamed model falls through to litellm or to no figure.
#
# Rates are USD per token. ``cache_read``/``cache_write`` fall back to ``input``
# when a provider does not price them separately.
#
# Source: litellm 1.87.0's bundled model_prices_and_context_window_backup.json,
# read on 2026-07-31. Verified against provider pricing pages where they publish
# one. Where a run has measured its own effective rates, pin them per-run with
# GARUDA_TOKEN_PRICES rather than editing this table — the snapshot is meant to
# be the published list price, not one account's negotiated one.
#
# Deliberately absent: the default model (`model/protocol.py::DEFAULT_MODEL`). It is
# an `openrouter/` model, so every call comes back with the provider's own
# `usage.cost_usd` and `estimate_cost` never reaches this table for it. Adding a
# guessed rate here would replace an exact figure with a worse one on the very model
# most runs use — and if the guess were ever consulted, a confidently wrong cost is
# the outcome this module's four-tier fallback exists to avoid.
SNAPSHOT: dict[str, dict[str, float]] = {
    "minimax-m2.5": {
        "input": 3e-07,
        "cache_read": 1.5e-07,
        "output": 1.1e-06,
    },
    "claude-sonnet-4-20250514": {
        "input": 3e-06,
        "cache_read": 3e-07,
        "cache_write": 3.75e-06,
        "output": 1.5e-05,
    },
    "gpt-4o-mini": {
        "input": 1.5e-07,
        "cache_read": 7.5e-08,
        "output": 6e-07,
    },
    "o4-mini": {
        "input": 1.1e-06,
        "cache_read": 2.75e-07,
        "output": 4.4e-06,
    },
    "gemini-2.5-flash": {
        "input": 3e-07,
        "cache_read": 3e-08,
        "output": 2.5e-06,
    },
    "gpt-oss-120b": {
        "input": 1.5e-07,
        "output": 6e-07,
    },
}


def match_price_key(model_name: str, keys: Iterable[str]) -> str | None:
    """The price-table key that names ``model_name``, or None.

    A key matches when it equals the model name or the name ends with ``"/"``
    plus the key, so provider prefixes are skipped but suffixed variants
    ("o4-mini-deep-research") never inherit their base model's ("o4-mini")
    rates. The longest matching key wins: "minimax/minimax-m2.5" over
    "minimax-m2.5".
    """
    if not model_name:
        return None
    matches = [
        key for key in keys if key and (model_name == key or model_name.endswith("/" + key))
    ]
    if not matches:
        return None
    return max(matches, key=len)


def snapshot_rates(model_name: str) -> dict[str, float] | None:
    """Per-token rates for ``model_name`` from the snapshot, or None.

    Matching follows :func:`match_price_key`: the full name or a trailing
    path suffix, longest key winning.
    """
    key = match_price_key(model_name, SNAPSHOT)
    return SNAPSHOT[key] if key is not None else None
