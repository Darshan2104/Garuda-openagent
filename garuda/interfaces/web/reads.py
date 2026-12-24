"""What the dashboard reads: the session list and one run's turn structure.

Deliberately thin. The two hard parts already exist and are already tested:
``eval/dashboard.py::row_from_session_meta`` turns a ``meta.json`` into
status/turns/tokens/cost/duration with all its on-disk coercion hardening, and
``observability/trajectory.py`` turns an ``events.jsonl`` into turns. This module
joins them and adds nothing of its own that could be wrong.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from typing import Any

from garuda.context.condenser import make_condenser
from garuda.core.buffer import ToolOutputBuffer
from garuda.core.events import SUBAGENT_LOG_DIR
from garuda.core.sessions import SessionStore
from garuda.core.sessions import validate_session_ref as _validate_session_ref
from garuda.eval.dashboard import row_from_session_meta
from garuda.interfaces.web.tail import tail_jsonl
from garuda.observability import event_log
from garuda.observability.lanes import ACP_EVENTS_FILE
from garuda.observability.trajectory import Run, TrajectoryReader

logger = logging.getLogger(__name__)

#: `?file=` is an enum, never a path. There is no filesystem parameter to defend.
RAW_FILES = ("meta.json", "messages.json", "state.json")

#: NAME_MAX on Linux and macOS: no session directory can have a longer name.
MAX_SESSION_REF = 255


def validate_session_ref(session_ref: str) -> str:
    """A session id from a URL: the store's own check, plus a length bound.

    Without the bound, an id longer than any file name reached the filesystem, whose
    ``ENAMETOOLONG`` read as a damaged session (``409 session_unreadable``) rather than
    the malformed request it is. Every dashboard route takes its ids through this."""
    if isinstance(session_ref, str) and len(session_ref) > MAX_SESSION_REF:
        raise ValueError(f"Invalid session id: longer than {MAX_SESSION_REF} characters.")
    return _validate_session_ref(session_ref)


#: A run list is a table; a ceiling keeps one request from reading ten thousand
#: meta.json files because a client sent limit=999999.
MAX_LIMIT = 500
DEFAULT_LIMIT = 100

#: One buffer can hold a whole `grep -r`. The UI asks for a slice; this is the cap on
#: what a single response will carry.
MAX_BUFFER_BYTES = 512 * 1024

#: How recently a log must have been written for its run to count as live.
#:
#: `meta.json` says `running` until a run *finishes writing it*, so a killed run — Ctrl-C, a
#: crash, a closed terminal — says `running` forever. Four sessions from a month ago did
#: exactly that on this machine. Anything keying off the status alone therefore polls those
#: runs for eternity, and the client that did so re-rendered the whole page every few
#: seconds. The log's mtime is the only evidence that something is actually happening.
LIVE_WINDOW_SECONDS = 90.0

#: How long a run whose process cannot be checked must have been silent before it is called
#: abandoned. Shorter silences are only "unknown": one long command writes no events either.
ABANDONED_AFTER_SECONDS = 3600.0

#: The run states that end nothing and prove nothing: the run recorded no outcome and is not
#: known to be working. The status filter's ``no_outcome`` matches all three.
NO_OUTCOME_STATES = ("crashed", "abandoned", "unknown")
#: The run states of work that is not over.
ACTIVE_RUN_STATES = ("running", "waiting", "queued")

#: The raw-event escape hatch serves a window, not a log. A finished harbor trial can
#: run to tens of thousands of events and no browser wants them in one response.
MAX_EVENT_WINDOW = 500

#: The largest session JSON document (meta, messages, state) a read will parse.
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024

#: How many open runs keep a warm reader. Each holds its session's events in memory,
#: so this is a memory ceiling as much as a cache size.
READER_CACHE_SIZE = 8


class ReaderCache:
    """Warm :class:`TrajectoryReader` instances, keyed by resolved path.

    Two reasons this exists rather than constructing a reader per request. A reader
    keeps a byte cursor, so a refetch of an open run reads only the bytes appended
    since the last one — which is what makes the detail view cheap to poll in step 6.
    And ``build_run`` is re-run over the accumulated events, so its cost is paid on
    new data only.

    **Each reader's own lock is held across ``refresh()``, deliberately.** A reader is
    not thread-safe: ``refresh`` reads its tail then extends its own event list, so two
    HTTP threads landing on one run would interleave those steps and append the same
    events twice — silently doubling every turn. Serializing the parse removes the
    entire class of bug, and the returned ``Run`` and event count are read from one
    consistent state. The lock is per reader, not the cache's: the first parse of a
    very large log must not stall every *other* run's detail view behind it.
    """

    def __init__(self, capacity: int = READER_CACHE_SIZE) -> None:
        self._capacity = max(1, capacity)
        self._readers: OrderedDict[Path, tuple[TrajectoryReader, threading.Lock]] = OrderedDict()
        self._lock = threading.Lock()

    def read(self, path: Path) -> tuple[Run, int]:
        """The current ``Run`` for a session or trial directory, and its event count."""
        with self._lock:
            entry = self._readers.pop(path, None)
            if entry is None:
                entry = (TrajectoryReader(path), threading.Lock())
            self._readers[path] = entry
            while len(self._readers) > self._capacity:
                self._readers.popitem(last=False)
        reader, lock = entry
        with lock:
            return reader.refresh(), reader.event_count

    def forget(self, path: Path) -> None:
        """Drop a reader. Only needed when a caller knows the file is gone — normal
        truncation and replacement are handled inside ``EventTail`` itself."""
        with self._lock:
            self._readers.pop(path, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._readers)


def _state_fields(meta: dict) -> dict:
    from garuda.runtime.session_state import effective_state, is_crashed, summary_label

    state = effective_state(meta)
    return {"state": state, "crashed": is_crashed(state), "state_label": summary_label(state)}


def _cache(readers: ReaderCache | None) -> ReaderCache:
    """``readers``, or a throwaway.

    Explicitly ``is not None`` and not ``readers or ReaderCache()``: ``ReaderCache``
    defines ``__len__``, so an *empty* cache is falsy and the ``or`` form silently
    substituted a throwaway on the first request of every run — the one request that
    most needed to seed the cache. It worked, which is what made it worth a helper.
    """
    return readers if readers is not None else ReaderCache()


def _pause(meta: dict[str, Any]) -> dict | None:
    """Why a stopped flow is paused, from the shared read model (``read_model.flow_pause``,
    the same fact the Sessions rows and ``garuda sessions --json`` carry), or ``None``."""
    from garuda.core.read_model import flow_pause

    try:
        return flow_pause(meta)
    except Exception:  # noqa: BLE001 - a pause that cannot be read leaves the row as recorded
        logger.exception("Dashboard could not read the pause of session %r", meta.get("session_id"))
        return None


def _activity(meta: dict[str, Any], store: SessionStore, *,
              asked: frozenset[str] = frozenset()) -> dict[str, Any]:
    """What a run is doing now, as one word (``run_state``), and the facts it was read from.

    The word is the Sessions page's for the same record (``session_state``: ``queued``,
    ``waiting``, ``crashed``, or the outcome), so the two lists cannot disagree, with two
    refinements: ``paused`` for a flow on a resumable stop, and, for a session that claims to
    be working while its process cannot be checked (a record from before owners were kept),
    what its log shows: ``running`` while it is written to, ``abandoned`` once it has been
    silent for :data:`ABANDONED_AFTER_SECONDS`, else ``unknown``. A flow has no log of its
    own, so silence says nothing about it and its own recorded process decides alone.

    ``live`` is whether there is something to follow: the process is proved alive, the log is
    being written, or a flow is working. ``stale`` is a run with no outcome that is not known
    to be working. ``asked`` names sessions a request held only by this dashboard waits on.
    """
    from garuda.core.read_model import approvals
    from garuda.runtime.session_state import ACTIVE_WORK

    session_id = meta.get("session_id") or ""
    fields = _state_fields(meta)
    state = fields["state"]
    # An external harness's session writes only its own trail; that is its log for liveness.
    written_ago = None
    if session_id:
        for path in (store.events_path(session_id),
                     store.session_dir(session_id) / ACP_EVENTS_FILE):
            written_ago = _seconds_since_write(path)
            if written_ago is not None:
                break
    writing = written_ago is not None and written_ago <= LIVE_WINDOW_SECONDS
    pause = None
    if state.get("work") not in ACTIVE_WORK:
        pause = _pause(meta)
        word = "paused" if pause else fields["state_label"]
        live = False
    elif fields["crashed"]:
        word, live = "crashed", False
    else:
        alive = state.get("process") == "live"
        live = alive or writing
        if state["work"] in ("queued", "waiting"):
            word = state["work"]
        elif session_id in asked or (session_id and any(
                not ask["expired"] for ask in approvals(store, session_id))):
            word = "waiting"
        elif live or meta.get("kind") == "flow":
            word, live = "running", True
        else:
            quiet = written_ago if written_ago is not None else _seconds_since(meta.get("updated_at"))
            word = ("abandoned" if quiet is not None and quiet >= ABANDONED_AFTER_SECONDS
                    else "unknown")
    return {**fields, "run_state": word, "live": live, "stale": word in NO_OUTCOME_STATES,
            "pause": pause,
            "written_ago_seconds": round(written_ago, 1) if written_ago is not None else None}


def _seconds_since(value: Any) -> float | None:
    stamp = _stamp(value)
    return None if stamp is None else max(0.0, time.time() - stamp.timestamp())


def summarize_session(meta: dict[str, Any], store: SessionStore, *,
                      asked: frozenset[str] = frozenset()) -> dict[str, Any]:
    """One row for the run list.

    Built from the raw ``meta.json`` a session wrote, so a run still in flight — with
    no ``usage``, no ``final_message`` and possibly a partial file — degrades to
    missing cells rather than failing the row.
    """
    row = asdict(row_from_session_meta(meta))
    session_id = meta.get("session_id") or ""
    events_path = store.events_path(session_id) if session_id else None
    has_events = bool(events_path and events_path.is_file())
    external_path = store.session_dir(session_id) / ACP_EVENTS_FILE if session_id else None
    has_external = bool(external_path and external_path.is_file())
    return {
        **row,
        **_recorded_counts(meta),
        "duration_ms": _duration_ms(meta, store, session_id),
        # `run_state`, `live`, `stale`, `pause` and the four independent facts (B.2). The
        # recorded `status` is surfaced as it is: a killed run says `running` forever, and
        # relabelling it "failed" would invent an outcome the harness never recorded.
        **_activity(meta, store, asked=asked),
        # `row.source` is truncated to 8 chars for the terminal table; the UI needs
        # the whole id to link anywhere.
        "session_id": session_id,
        "task": meta.get("task"),
        # The session's human name, so a row can tell near-identical tasks apart.
        "name": meta.get("name") if isinstance(meta.get("name"), str) else None,
        "agent": meta.get("agent"),
        "mode": meta.get("mode"),
        "workspace": meta.get("workspace"),
        "created_at": meta.get("created_at"),
        "updated_at": meta.get("updated_at"),
        "resumed_from": meta.get("resumed_from"),
        "final_message": meta.get("final_message"),
        "metrics": meta.get("metrics"),
        "acceptance": meta.get("acceptance"),
        "has_events": has_events,
        "events_bytes": events_path.stat().st_size if has_events else 0,
        "has_external_events": has_external,
    }


def list_runs(
    store: SessionStore,
    *,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
    status: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    query: str | None = None,
    asked: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """The run list, newest first, filtered, as one window of ``limit`` rows from ``offset``.

    Filtering happens after the read because ``list_sessions`` is the only thing that
    knows how to sort and how to skip an unreadable session; re-implementing that here
    to push filters down would duplicate its defensive behaviour.

    Every session is filtered before the window is cut, so ``total`` and a search cover
    the whole store, not only its newest ``MAX_LIMIT`` (a search over 5,000 sessions used
    to find the matches among the newest 500 and report that as the total). Only the rows
    the response carries are summarized, since each one stats its log.
    """
    from garuda.interfaces.web.session_index import unreadable_report

    limit = max(0, min(limit, MAX_LIMIT))
    offset = max(0, offset)
    # Every session, so the total and a search cover the whole store. A session that cannot
    # be read is skipped and counted rather than failing the whole list.
    unreadable: list[str] = []
    metas = store.list_sessions(limit=None, unreadable=unreadable)
    matched = []
    needle = (query or "").strip().lower()
    for meta in metas:
        if agent and meta.get("agent") != agent:
            continue
        if model and model not in _text(meta.get("model")):
            continue
        # The Sessions search's own text (name, model, runtime... too), so the same words find
        # the same runs on both pages.
        if needle and needle not in _session_haystack(meta):
            continue
        if status and not _matches_status(meta, status, store, asked):
            continue
        matched.append(meta)
    # Only the rows the response carries are summarized (each one stats its log).
    window = matched[offset:offset + limit]
    rows = []
    for meta in window:
        try:
            rows.append(summarize_session(meta, store, asked=asked))
        except Exception:
            name = meta.get("session_id")
            logger.exception("Dashboard could not summarize session %r", name)
            unreadable.append(name if isinstance(name, str) else "?")
    failed = len(window) - len(rows)
    # The agent filter offers every agent in the store, not only those in this window.
    agents = sorted({a for a in (m.get("agent") for m in metas) if isinstance(a, str) and a})
    return {"runs": rows, "total": len(matched) - failed, "limit": limit, "offset": offset,
            "agents": agents, "unreadable_sessions": unreadable_report(unreadable)}


def _text(value: Any) -> str:
    """A field filters match against: a recorded string, or nothing."""
    return value if isinstance(value, str) else ""


#: Token fields a run's ``usage`` may carry; each is read only when it was recorded.
_TOKEN_FIELDS = ("prompt_tokens", "completion_tokens", "total_tokens")


def _count_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return int(value)


def _recorded_counts(meta: dict[str, Any]) -> dict[str, Any]:
    """Turns and tokens as the session recorded them; ``None`` where nothing was recorded.

    ``row_from_session_meta`` zero-fills both: ``begin`` writes ``turns: 0`` for every
    session and only the native finisher replaces it, and absent usage reads as 0 tokens.
    An external-harness session or a flow records neither, so its row said "0 turns,
    0 tokens" where the truth is "not recorded". A turn count is believed when the native
    finisher wrote it (that writer always records ``usage``) or a writer recorded a positive
    count (the SDK's ACP turns); a token count only when ``usage`` carries it.
    """
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else None
    turns = _count_or_none(meta.get("turns"))
    if turns == 0 and usage is None:
        turns = None
    counts = {name: _count_or_none((usage or {}).get(name)) for name in _TOKEN_FIELDS}
    if counts["total_tokens"] is None and None not in (counts["prompt_tokens"],
                                                         counts["completion_tokens"]):
        counts["total_tokens"] = counts["prompt_tokens"] + counts["completion_tokens"]
    return {"turns": turns, **counts}


#: Step receipts read at most for one flow's end time.
MAX_FLOW_RECEIPTS = 200


def _stamp(value: Any):
    from datetime import timezone

    from garuda.eval.costs import parse_timestamp

    parsed = parse_timestamp(value) if isinstance(value, str) else None
    if parsed is not None and parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _flow_end(store: SessionStore, session_id: str) -> str | None:
    """The latest time a flow's step receipts recorded, or ``None``.

    A flow written before #763 never advanced its own ``updated_at``, so its created and
    updated stamps are one instant while its steps ran for minutes. Each step receipt
    records when that attempt settled.
    """
    directory = store.session_dir(session_id) / "flow" / "receipts"
    if not directory.is_dir():
        return None
    latest, latest_text = None, None
    for path in sorted(directory.glob("*.json"))[:MAX_FLOW_RECEIPTS]:
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(receipt, dict):
            continue
        for key in ("finished_at", "recorded_at"):
            stamp = _stamp(receipt.get(key))
            if stamp is not None and (latest is None or stamp > latest):
                latest, latest_text = stamp, receipt[key]
    return latest_text


def _duration_ms(meta: dict[str, Any], store: SessionStore, session_id: str) -> int | None:
    """Wall-clock time from the session's recorded start to its recorded end.

    ``None`` when no end was recorded: ``begin`` stamps ``created_at`` and ``updated_at``
    with one instant, and a writer that never advances ``updated_at`` (an external
    harness's settle, a pre-#763 flow) leaves them equal, which used to render as "0ms".
    A flow ends at the later of its own ``updated_at`` and its step receipts.
    """
    start, end = _stamp(meta.get("created_at")), _stamp(meta.get("updated_at"))
    if meta.get("kind") == "flow" and session_id:
        receipt_end = _stamp(_flow_end(store, session_id))
        if receipt_end is not None and (end is None or receipt_end > end):
            end = receipt_end
    if start is None or end is None or end <= start:
        return None
    return int((end - start).total_seconds() * 1000)


def _matches_status(meta: dict[str, Any], status: str, store: SessionStore,
                    asked: frozenset[str]) -> bool:
    """The status filter: what the run is doing now, or how it ended.

    An unfinished run matches the word its row shows (``run_state``) and nothing else, so
    ``running`` never returns a killed run whose record still says so; ``no_outcome`` matches
    every run that recorded none and is not known to be working. A finished one matches its
    outcome: native runs record ``success`` and external harnesses and flows ``completed``
    for the same outcome, and a paused flow answers both ``paused`` and its recorded outcome,
    as on the Sessions list. A record whose state cannot be read is kept, so the summary step
    reports it as unreadable.
    """
    from garuda.runtime.session_state import ACTIVE_WORK

    try:
        fields = _state_fields(meta)
        if fields["state"].get("work") in ACTIVE_WORK:
            word = _activity(meta, store, asked=asked)["run_state"]
            return word == status or (status == "no_outcome" and word in NO_OUTCOME_STATES)
        if status == "paused":
            return _pause(meta) is not None
    except Exception:
        return True
    if status in ACTIVE_RUN_STATES:
        return False
    return (status in (meta.get("status"), fields["state_label"])
            or (status == "success" and fields["state"].get("outcome") == "completed"))


def condenser_threshold(name: str | None) -> float | None:
    """The usage fraction at which this run's condenser fires, or ``None``.

    Built by asking the actual condenser rather than copying a number into the
    frontend. The default strategy fires at 0.75 and ``recent_window`` at 0.85, so a
    single hardcoded threshold would draw the wrong line on most runs — and a line in
    the wrong place on a context-pressure chart is worse than no line, because it is
    read as the reason a compaction did or didn't happen.

    ``None`` for an unknown strategy, and for ``summarizing``, which has no trigger
    fraction of its own — it compacts when asked to.
    """
    if not name:
        return None
    try:
        condenser = make_condenser(name)
    except (ValueError, TypeError):
        return None
    for attribute in ("microcompact_fraction", "trigger_fraction"):
        value = getattr(condenser, attribute, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1:
            return float(value)
    return None


def read_run(
    store: SessionStore, session_id: str, *, readers: ReaderCache | None = None,
    asked: frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    """One run, turn-structured. ``None`` when the session has no readable log."""
    session_id = validate_session_ref(session_id)
    directory = store.session_dir(session_id)
    if not directory.is_dir():
        return None
    meta = _load_json(directory / "meta.json")
    meta = meta if isinstance(meta, dict) else {}
    run, event_count = _cache(readers).read(directory)
    row = summarize_session({**meta, "session_id": session_id}, store, asked=asked)
    return {
        "run": row,
        "failure_evidence": _failure(store, row),
        "meta": meta,
        "trajectory": run.to_dict(include_events=False),
        "event_count": event_count,
        "condenser_threshold": condenser_threshold((run.config or {}).get("condenser")),
        "external": external_trail(directory, meta, session_id=session_id),
    }


def _failure(store: SessionStore, row: dict[str, Any]) -> dict[str, Any] | None:
    """Why a run that ended badly did, from the shared causal projection the session page
    reads (bounded, credentials removed): its original cause and its terminal event's error.
    ``None`` for every other run, and when the projection cannot be read."""
    if (row["state"] or {}).get("outcome") not in ("failed", "refused"):
        return None
    from garuda.core import read_model

    try:
        evidence = read_model.failure_evidence(store, row["session_id"])
    except Exception:  # noqa: BLE001 - the page then says no cause could be read
        logger.warning("Dashboard could not read why session %r failed", row["session_id"],
                       exc_info=True)
        return None
    return {key: evidence.get(key) for key in ("original_cause", "failure_observation")}


#: External event kinds counted per turn, in display order.
EXTERNAL_KINDS = ("message", "tool_call", "tool_result", "approval_request", "error")


def external_trail(directory: Path, meta: dict[str, Any], *,
                   session_id: str | None = None) -> dict[str, Any] | None:
    """What Garuda recorded of an external harness's run: who ran, per-turn event counts,
    approvals and the last usage report. ``None`` for a session with no external events.

    Garuda keeps only the shape of an external trail (kinds, turns, prompt digests), never
    the harness's own messages or tool calls, so this is all a trajectory can show.
    """
    from garuda.observability.usage import reported_usage

    path = directory / ACP_EVENTS_FILE
    if not path.is_file():
        return None
    turns: dict[int, dict[str, int]] = {}
    prompts = 0
    try:
        with event_log.open_trail(directory) as handle:  # every rotated part, in order
            for line in handle:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict) or not isinstance(event.get("turn"), int):
                    continue
                kind = event.get("kind")
                if kind == "outbound_prompt":
                    prompts += 1
                elif kind in EXTERNAL_KINDS:
                    row = turns.setdefault(event["turn"], dict.fromkeys(EXTERNAL_KINDS, 0))
                    row[kind] += 1
    except OSError:
        return None
    role = meta.get("role") if isinstance(meta.get("role"), dict) else {}
    approvals = [{"action": str(v.get("action") or "")[:200], "outcome": v.get("outcome"),
                  **({k: v.get(k) for k in ("tool_kind", "reason")}
                     if v.get("via") == "confined-readonly" else {})}
                 for k, v in sorted(meta.items())
                 if k.startswith("approval:") and isinstance(v, dict)]
    return {
        "runtime": role.get("runtime_id") or meta.get("agent"),
        "identity": {key: role.get(key) for key in ("name", "model_id", "effort",
                                                     "harness_mode", "write_policy",
                                                     "permissions")} if role else None,
        "adapter": role.get("adapter"),
        "options": role.get("acp_options"),
        "turns": [{"turn": turn, **counts} for turn, counts in sorted(turns.items())],
        "prompts_sent": prompts,
        "approvals": approvals,
        # The adapter's own usage/cost figure, labelled as such (#691).
        "reported_usage": reported_usage(session_id) if session_id else None,
        "note": ("The harness's own messages and tool calls are not stored; only their counts. "
                 "Message events include streamed chunks and informational updates such as "
                 "usage reports."),
    }


def read_events(
    store: SessionStore,
    session_id: str,
    *,
    start: int = 0,
    limit: int = MAX_EVENT_WINDOW,
    readers: ReaderCache | None = None,
) -> dict[str, Any] | None:
    """A window of the verbatim log, addressed by **index**, for the escape hatch.

    Indices, not byte offsets, because that is what the trajectory graph references:
    ``Turn.events`` is a list of positions in ``Run.events``, so "show me the raw events
    behind this turn" is a slice. The live tail is byte-addressed instead and is a
    separate route — a cursor needs bytes, a cross-reference needs indices, and
    conflating them would make one of the two wrong.
    """
    session_id = validate_session_ref(session_id)
    directory = store.session_dir(session_id)
    if not directory.is_dir():
        return None
    run, event_count = _cache(readers).read(directory)
    start = max(0, start)
    limit = max(0, min(limit, MAX_EVENT_WINDOW))
    window = run.events[start : start + limit]
    return {
        "start": start,
        "limit": limit,
        "count": len(window),
        "total": event_count,
        "events": window,
    }


def read_subagent(
    store: SessionStore,
    session_id: str,
    sub_session_id: str,
    *,
    readers: ReaderCache | None = None,
) -> dict[str, Any] | None:
    """One nested run's own turn structure, from the sibling log beside its parent's.

    ``sub_session_id`` goes through ``validate_session_ref`` — the same guard the parent id
    gets — because it reaches this function from a URL. It is a session id in every sense
    (``EventStore`` generates it the same way), so it gets the same validator rather than a
    second, weaker one written for the occasion.

    ``None`` when there is no such log, which includes every subagent invoked before this
    build started persisting them. That reads as "not recorded", not as an error.
    """
    session_id = validate_session_ref(session_id)
    sub_session_id = validate_session_ref(sub_session_id)
    path = store.session_dir(session_id) / SUBAGENT_LOG_DIR / f"{sub_session_id}.jsonl"
    if not path.is_file():
        return None
    run, event_count = _cache(readers).read(path)
    return {
        "session_id": sub_session_id,
        "parent_session_id": session_id,
        "trajectory": run.to_dict(include_events=False),
        "event_count": event_count,
        "bytes": path.stat().st_size,
    }


def read_raw(store: SessionStore, session_id: str, name: str | None) -> Any | None:
    """One of three named documents from a session directory.

    ``name`` is matched against a fixed tuple, so this cannot be turned into an
    arbitrary-file read however the parameter is spelled. Deliberately **required**
    with no default: an enum has no sensible default, and ``parse_qs`` drops a blank
    value, so a client sending ``?file=`` would otherwise be silently served
    ``meta.json`` instead of being told it asked for nothing.
    """
    if name not in RAW_FILES:
        raise ValueError(
            f"`file` must be one of {', '.join(RAW_FILES)}; got {name!r}."
        )
    session_id = validate_session_ref(session_id)
    return _load_json(store.session_dir(session_id) / name)


def list_buffers(store: SessionStore, session_id: str) -> list[dict[str, Any]]:
    """Archived tool output for a session, for expanding a ``[buffer:…]`` stub."""
    session_id = validate_session_ref(session_id)
    # `root` is the buffers directory itself, not the sessions root — passing the
    # latter would look for *.txt beside the session dirs and always find none.
    buffer = ToolOutputBuffer(session_id=session_id, root=store.session_dir(session_id) / "buffers")
    return [asdict(ref) for ref in buffer.list_buffers()]


def read_buffer(store: SessionStore, session_id: str, buffer_id: str) -> dict[str, Any] | None:
    """One buffer's contents, capped.

    The id goes through ``ToolOutputBuffer``, whose own path builder already
    sanitises it — reusing that rather than writing a second validator.
    """
    session_id = validate_session_ref(session_id)
    # `root` is the buffers directory itself, not the sessions root — passing the
    # latter would look for *.txt beside the session dirs and always find none.
    buffer = ToolOutputBuffer(session_id=session_id, root=store.session_dir(session_id) / "buffers")
    try:
        content = buffer.read(buffer_id)
    except KeyError:
        # `read` raises rather than returning None for a missing buffer, and an id the
        # client made up is a 404, not a 500.
        return None
    truncated = len(content) > MAX_BUFFER_BYTES
    return {
        "buffer_id": buffer_id,
        "content": content[:MAX_BUFFER_BYTES],
        "truncated": truncated,
        "bytes": len(content),
    }


def tail_run(
    store: SessionStore, session_id: str, *, offset: int = 0
) -> dict[str, Any] | None:
    """One poll of a live run: new events plus the status that says whether to keep going.

    Status travels with the events deliberately. Two requests — one for the tail, one for
    the status — can interleave such that the client sees ``finished`` and then a batch of
    events it decides not to render, or sees ``running`` forever because the status read
    landed first. One response cannot disagree with itself.
    """
    session_id = validate_session_ref(session_id)
    directory = store.session_dir(session_id)
    if not directory.is_dir():
        return None
    events_path = store.events_path(session_id)
    result = tail_jsonl(events_path, offset)
    meta = _load_json(directory / "meta.json")
    meta = meta if isinstance(meta, dict) else {}
    activity = _activity({**meta, "session_id": session_id}, store)
    return {
        **result.as_dict(),
        "status": meta.get("status"),
        **activity,
        "session_id": session_id,
        # `eof and not running` is the client's stop condition, and it needs both halves
        # from the same read: a finished run whose last events have not been consumed yet
        # must keep polling.
        "running": activity["live"],
    }


def trajectory_from(path: Path) -> Run:
    """A Run from any events.jsonl-bearing directory."""
    return TrajectoryReader(path).refresh()


def _seconds_since_write(path: Path | None) -> float | None:
    """How long ago this file was last written, or ``None`` if it cannot be told."""
    if path is None:
        return None
    try:
        return max(0.0, time.time() - path.stat().st_mtime)
    except OSError:
        return None


def _load_json(path: Path) -> Any | None:
    """Parse a JSON document off disk, or ``None``.

    Defensive rather than using ``SessionStore.load_meta``, whose bare ``json.loads``
    raises on the partial ``meta.json`` a still-running session can have on disk.
    """
    try:
        if path.stat().st_size > MAX_DOCUMENT_BYTES:
            # Bounded: one oversized record must not be read whole into memory per request.
            logger.warning("Not reading %s: over %d bytes", path.name, MAX_DOCUMENT_BYTES)
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.debug("Unreadable JSON at %s", path, exc_info=True)
        return None


# --- the Sessions page: one page of the list -------------------------------------------

def _session_haystack(meta: dict[str, Any]) -> str:
    """The text the Sessions search matches: id, name, task, model, agent, role, runtime,
    workspace and branch, as recorded."""
    parts = [meta.get(key) for key in ("session_id", "name", "task", "model", "agent",
                                        "workspace", "branch", "kind", "origin")]
    role = meta.get("role")
    if isinstance(role, dict):
        parts.append(role.get("name"))
    segments = meta.get("runtime_segments")
    if isinstance(segments, list):
        parts.extend(s.get("runtime_id") for s in segments if isinstance(s, dict))
    return "\n".join(str(part) for part in parts if part).lower()


def _list_summary(meta: dict[str, Any]) -> tuple[str, str | None, bool]:
    """What the Sessions list filters on, from the record alone: ``(search text, state
    label, readable)``. The label is ``None`` when it depends on a live owner probe (a
    session whose process was last recorded starting or live), which is never memoized.
    A pure function of the record, so :meth:`CachedSessionStore.summaries` reuses it
    until the record changes."""
    from garuda.runtime.session_state import effective_state, summary_label

    probed = []

    def no_probe(_owner):
        probed.append(True)
        return None

    try:
        state_label = summary_label(effective_state(meta, liveness=no_probe))
    except Exception:  # a field of the wrong type: reported unreadable, not a 500
        return "", None, False
    return _session_haystack(meta), (None if probed else state_label), True


def _live_label(meta: dict[str, Any]) -> str:
    from garuda.runtime.session_state import effective_state, summary_label

    return summary_label(effective_state(meta))


def session_page(store: SessionStore, *, limit: int, offset: int = 0, query: str | None = None,
                 label: str | None = None, queue=None) -> dict[str, Any]:
    """One page of the Sessions list, newest first, filtered across *every* session.

    The rows are the shared read model's (``read_model.listed_row``), the same ones
    ``read_model.sessions`` and ``garuda sessions --json`` build; this only selects which.
    ``total`` counts every readable session, ``matched`` those the search and state filter
    keep, and ``counts`` the state labels among the sessions the search keeps, so a state
    chip can say how many it would show. Full rows are built only for the page returned.

    The listing is the dashboard's tolerant one (a record that cannot be read is skipped
    and counted in ``unreadable_sessions``). On :class:`CachedSessionStore` the search text
    and state of each session are memoized per record, so a warm request parses only the
    page it returns and the sessions whose state needs a live owner probe.
    """
    from garuda.core import read_model
    from garuda.interfaces.web.resilience import rows_isolating
    from garuda.interfaces.web.session_index import unreadable_report

    unreadable: list[str] = []
    if hasattr(store, "summaries"):
        summaries = store.summaries(_list_summary, unreadable=unreadable)
        probe = [name for name, (_text, state_label, ok) in summaries if ok and state_label is None]
        live = {}
        for meta in store.listed(probe, unreadable=unreadable):
            try:
                live[meta.get("session_id")] = _live_label(meta)
            except Exception:
                live[meta.get("session_id")] = None
        entries = [(name, text, state_label if state_label is not None else live.get(name), ok)
                   for name, (text, state_label, ok) in summaries]
    else:
        metas = store.list_sessions(limit=None, unreadable=unreadable)
        entries = []
        for meta in metas:
            text, state_label, ok = _list_summary(meta)
            if ok and state_label is None:
                state_label = _live_label(meta)
            # Keyed by position: a damaged record's session_id need not be a string.
            entries.append((len(entries), text, state_label, ok))
    needle = (query or "").strip().lower()
    counts: dict[str, int] = {}
    matched: list = []
    total = 0
    for key, text, state_label, ok in entries:
        if not ok or state_label is None:
            name = key if isinstance(key, str) else metas[key].get("session_id")
            logger.warning("Dashboard could not read the state of session %r", name)
            unreadable.append(name if isinstance(name, str) else "?")
            continue
        total += 1
        if needle and needle not in text:
            continue
        counts[state_label] = counts.get(state_label, 0) + 1
        if label and state_label != label:
            continue
        matched.append(key)
    selected = matched[offset:offset + limit]
    if hasattr(store, "listed"):
        page = store.listed(selected, unreadable=unreadable)
    else:
        page = [metas[key] for key in selected]
    index = read_model._queue_index(queue)
    rows = rows_isolating(
        lambda chunk: [read_model.listed_row(store, meta, queue_index=index) for meta in chunk],
        page, unreadable)
    end = offset + len(selected)
    return {"sessions": rows, "total": total, "matched": len(matched), "counts": counts,
            "offset": offset, "limit": limit,
            "next_offset": end if end < len(matched) else None,
            "unreadable_sessions": unreadable_report(unreadable)}
