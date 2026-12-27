"""``GET /api/activity``: every piece of recorded work as one list, for the Activity page (#1273).

The Runs list and the Sessions list are two views of the same session store. This is the one
the page shows: a row is the Sessions list's own row (``read_model.listed_row``) with the Runs
list's figures beside it (``run``, ``reads.summarize_session``) and what the filters need
(``activity``). ``/api/runs`` and ``/api/sessions`` are unchanged.

**One status per row.** What it is doing, or how it ended, in one word of :data:`STATUSES`.
The status filter, its counts and the row all read that word, so they cannot disagree.

**Quiet by default, never silent.** Two kinds of row would bury recent work in a store of a
thousand sessions, so without a search they are left out *and counted* in ``folded``:

* ``stopped``: sessions that ended without recording an outcome more than a day ago. They
  are listed when the status filter asks for them, or with ``fold=0``;
* ``steps``: a session inside a flow (a step's own, or an agent's it gave work), whose flow is in the store. The flow's page has them.
  ``steps=1`` lists them.

A search looks through everything. Work that is going on now comes first, then newest first.

**Cost.** The filters cover every session, so what they read is computed once per record and
kept until it changes (``CachedSessionStore.summaries``). A record that says it is still
working also needs a look at its process on each request; one whose process is proved gone
stays gone, so that answer is kept too. Full rows are built only for the page returned.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from garuda.interfaces.web import reads
from garuda.interfaces.web.resilience import rows_isolating

logger = logging.getLogger(__name__)

#: Every status, in the order the filter offers them.
STATUSES = ("working", "waiting", "queued", "paused", "completed", "failed", "refused",
            "cancelled", "crashed", "no_outcome")
#: Still going on: listed before everything that is over.
ACTIVE = ("working", "waiting", "queued")
#: Ended without an outcome: folded once old.
STOPPED = ("crashed", "no_outcome")
FOLD_AFTER_SECONDS = 24 * 3600.0
MAX_NAME = 200


def _name(value: Any) -> str | None:
    return value[:MAX_NAME] if isinstance(value, str) and value else None


def model_name(meta: dict) -> str | None:
    """The model a person would name: what the harness reported, else what was asked for,
    without the ``acp:<harness>/`` prefix. ``None`` when only a harness is known."""
    from garuda.core.read_model import reported_model

    reported = reported_model(meta)
    if reported:
        return _name(reported)
    model = meta.get("model")
    if not isinstance(model, str) or model == "flow":
        return None
    if model.startswith("acp:"):
        model = model.partition("/")[2]
    return _name(model)


def _facts(meta: dict[str, Any]) -> dict[str, Any] | None:
    """What the filters read, from the record alone; ``None`` when it cannot be read.

    ``status`` is ``None`` when it depends on more than the record: the work is recorded as
    going on. A pure function of the record, as ``CachedSessionStore.summaries`` needs."""
    from garuda.core.read_model import flow_pause
    from garuda.interfaces.web.today import flow_of
    from garuda.runtime.session_state import ACTIVE_WORK, effective_state

    try:
        state = effective_state(meta, liveness=lambda _owner: None)
        if state.get("work") in ACTIVE_WORK:
            status = None
        elif flow_pause(meta) is not None:
            status = "paused"
        else:
            status = state.get("outcome")
            status = status if status in STATUSES else "no_outcome"
        flow = meta.get("flow")
        return {
            "status": status,
            "outcome": state.get("outcome"),
            "text": reads._session_haystack(meta),
            "flow": _name(flow.get("name")) if isinstance(flow, dict) else None,
            "model": model_name(meta),
            "agent": _name(meta.get("agent")),
            "parent": _name(flow_of(meta)),
            "updated": meta.get("updated_at") or "",
            # A flow a dashboard started may be resumable after a crash: never folded away.
            "owned": isinstance(meta.get("flow_operation"), dict),
        }
    except Exception:  # noqa: BLE001 - a field of the wrong type: reported unreadable, not a 500
        return None


#: run_state (``reads._activity``) to status, for work recorded as going on.
_NOW = {"running": "working", "waiting": "waiting", "queued": "queued", "crashed": "crashed"}


def _status_now(store, meta: dict[str, Any], asked: frozenset[str]) -> str:
    word = reads._activity(meta, store, asked=asked)["run_state"]
    return _NOW.get(word, "no_outcome")


def _summaries(store, unreadable: list[str]) -> list[tuple[str, dict | None]]:
    if hasattr(store, "summaries"):
        return store.summaries(_facts, unreadable=unreadable)
    return [(meta.get("session_id"), _facts(meta))
            for meta in store.list_sessions(limit=None, unreadable=unreadable)]


def _records(store, names: list[str], unreadable: list[str]) -> list[dict]:
    if hasattr(store, "listed"):
        return store.listed(names, unreadable=unreadable)
    wanted = {name: at for at, name in enumerate(names)}
    metas = [m for m in store.list_sessions(limit=None, unreadable=[]) if m.get("session_id") in wanted]
    return sorted(metas, key=lambda m: wanted[m["session_id"]])


def _resolve(store, entries, asked: frozenset[str], unreadable: list[str]) -> dict[str, str]:
    """The status of every session recorded as still going on."""
    open_ = {name: facts for name, facts in entries if facts and facts["status"] is None}
    out = {name: "crashed" for name, facts in open_.items() if facts.get("gone")}
    for meta in _records(store, [n for n in open_ if n not in out], unreadable):
        name = meta.get("session_id")
        try:
            out[name] = _status_now(store, meta, asked)
        except Exception:  # noqa: BLE001 - one record must not take the list down
            logger.exception("Dashboard could not read the state of session %r", name)
            continue
        if out[name] == "crashed":
            # Kept in the record's own facts, which the store drops when the record changes.
            open_[name]["gone"] = True
    return out


def _matches(facts: dict, status: str) -> bool:
    """The status filter, meaning what it means on ``/api/runs``: a paused flow also answers
    its recorded outcome, and ``no_outcome`` every run that recorded none, crashed ones too."""
    word = facts["status"]
    return (word == status or (word == "paused" and facts["outcome"] == status)
            or (status == "no_outcome" and word in STOPPED))


def _age(updated: str) -> float:
    stamp = reads._stamp(updated)
    return float("inf") if stamp is None else time.time() - stamp.timestamp()


def _counted(values) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return [{"name": name, "count": counts[name]}
            for name in sorted(counts, key=lambda n: (-counts[n], n.lower()))]


def page(store, *, limit: int, offset: int = 0, query: str | None = None,
         status: str | None = None, flow: str | None = None, model: str | None = None,
         agent: str | None = None, fold: bool = True, steps: bool = False,
         asked: frozenset[str] = frozenset(), queue=None) -> dict[str, Any]:
    """One page of the list. ``total`` counts every readable session, ``matched`` the rows
    this answer pages through, ``counts`` the statuses among what the other filters keep, and
    ``folded`` what was left out of it. ``flows``, ``models`` and ``agents`` are what the
    filters can offer, over the whole store."""
    from garuda.core import read_model
    from garuda.interfaces.web.session_index import unreadable_report

    unreadable: list[str] = []
    entries = _summaries(store, unreadable)
    now = _resolve(store, entries, asked, unreadable)
    rows: dict[str, dict] = {}
    for name, facts in entries:
        word = facts and (facts["status"] or now.get(name))
        if not word:
            if name not in unreadable:
                unreadable.append(name if isinstance(name, str) else "?")
            continue
        rows[name] = {**facts, "status": word}
    # A question asked by a step stops its flow: the flow is what the list shows, so it says so.
    for facts in list(rows.values()):
        flow_row = rows.get(facts["parent"])
        if facts["status"] == "waiting" and flow_row and flow_row["status"] == "working":
            flow_row["status"] = "waiting"
    # A flow used the models of its steps: its own record names none.
    models: dict[str, set[str]] = {
        name: {facts["model"]} if facts["model"] else set() for name, facts in rows.items()}
    for facts in rows.values():
        if facts["parent"] in rows and facts["model"]:
            models[facts["parent"]].add(facts["model"])

    needle = (query or "").strip().lower()
    folded = {"stopped": 0, "steps": 0}
    counts: dict[str, int] = {}
    matched: list[str] = []
    for name, facts in rows.items():
        if needle and needle not in facts["text"]:
            continue
        if flow and facts["flow"] != flow:
            # A step belongs to its flow, by name too.
            if not (facts["parent"] in rows and rows[facts["parent"]]["flow"] == flow):
                continue
        if model and model not in models[name]:
            continue
        if agent and facts["agent"] != agent:
            continue
        wanted = not status or _matches(facts, status)
        if not needle and not steps and facts["parent"] in rows:
            folded["steps"] += wanted
            continue
        counts[facts["status"]] = counts.get(facts["status"], 0) + 1
        if not wanted:
            continue
        if (fold and not needle and not status and facts["status"] in STOPPED
                and not facts["owned"] and _age(facts["updated"]) > FOLD_AFTER_SECONDS):
            folded["stopped"] += 1
            continue
        matched.append(name)
    matched.sort(key=lambda name: rows[name]["status"] not in ACTIVE)  # stable: newest first

    selected = matched[offset:offset + limit]
    index = read_model._queue_index(queue)

    def build(chunk: list[dict]) -> list[dict]:
        out = []
        for meta in chunk:
            name = meta.get("session_id")
            stop = read_model._flow_stop(meta.get("flow_stop"))
            out.append({
                **read_model.listed_row(store, meta, queue_index=index),
                "run": reads.summarize_session(meta, store, asked=asked),
                "activity": {
                    "status": rows[name]["status"], "flow": rows[name]["flow"],
                    "models": sorted(models[name]),
                    "stop": {k: stop[k] for k in ("code", "step")} if stop else None,
                    "error_code": _name(meta.get("error_code")),
                },
            })
        return out

    built = rows_isolating(build, _records(store, selected, unreadable), unreadable)
    end = offset + len(selected)
    return {
        "rows": built, "total": len(rows), "matched": len(matched), "counts": counts,
        "folded": folded, "offset": offset, "limit": limit,
        "next_offset": end if end < len(matched) else None,
        "flows": _counted(f["flow"] for f in rows.values() if f["flow"]),
        "models": _counted(m for name in rows for m in models[name]),
        "agents": _counted(f["agent"] for f in rows.values() if f["agent"]),
        "unreadable_sessions": unreadable_report(unreadable),
    }
