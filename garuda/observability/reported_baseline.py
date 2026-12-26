"""What harness sessions had reported before a range began (#1272).

A harness's cost is a running total (:mod:`garuda.observability.reported_cost`), so a range
may count only what a session added in it, and that needs the session's highest earlier
figure however old it is. A session can be resumed after months, so every month the ledger
keeps is searched. A month file is hundreds of thousands of lines, of which only the snapshot
lines with a cost are parsed, and its result is kept in memory until the file changes.

When the earlier part is gone (its month was pruned or deleted) the first figure still
present cannot be split into old and new. :func:`lost_starts` names those sessions, and
their first figure is then left out and the sum marked incomplete.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path

from garuda.observability.ledger import SNAPSHOT, VERSION, Ledger, month_of
from garuda.observability.reported_cost import cost_of, harness_session

_MARKS = (SNAPSHOT.encode(), b'"cost_usd"')
#: Per month file: what identifies its content, and each harness session's highest report.
_MONTHS: dict[Path, tuple[tuple, dict[tuple, dict]]] = {}
_LOCK = threading.Lock()


def _keep_highest(highest: dict[tuple, dict], row: dict) -> None:
    cost, unit = cost_of(row), harness_session(row)
    if cost is not None and (unit not in highest or cost > cost_of(highest[unit])):
        highest[unit] = row


def _month(path: Path) -> dict[tuple, dict]:
    with path.open("rb") as handle:
        stat = os.fstat(handle.fileno())
        identity = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
        known = _MONTHS.get(path)
        if known and known[0] == identity:
            return known[1]
        highest: dict[tuple, dict] = {}
        for line in handle:
            if not all(mark in line for mark in _MARKS):
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("kind") == SNAPSHOT \
                    and row.get("version") == VERSION and isinstance(row.get("time"), (int, float)):
                _keep_highest(highest, row)
    _MONTHS[path] = (identity, highest)
    return highest


def read(ledger: Ledger, since: float) -> tuple[list[dict], list[dict]]:
    """The records from ``since`` on, and the highest earlier report of each harness session
    that reported a cost among them."""
    day = datetime.fromtimestamp(since, timezone.utc)
    month_start = day.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()
    rows = list(ledger.records(since=month_start))
    records = [r for r in rows if r["time"] >= since]
    wanted = {harness_session(r) for r in records
              if r.get("kind") == SNAPSHOT and cost_of(r) is not None}
    highest: dict[tuple, dict] = {}
    for row in rows if wanted else ():
        if row["time"] < since and row.get("kind") == SNAPSHOT and harness_session(row) in wanted:
            _keep_highest(highest, row)
    if wanted:
        older = [path for path in ledger.files() if path.stem < month_of(since)]
        with _LOCK:
            for path in [p for p in _MONTHS if p.parent == ledger.root and p not in older]:
                del _MONTHS[path]
            for path in older:
                try:
                    month = _month(path)
                except OSError:
                    continue
                for unit in wanted & month.keys():
                    _keep_highest(highest, month[unit])
    return records, list(highest.values())


def lost_starts(metas: Iterable[dict], ledger: Ledger) -> frozenset[str]:
    """The Garuda and harness session ids of sessions begun in a month whose ledger file is
    gone. A session whose own record is gone too cannot be told."""
    kept = {path.stem for path in ledger.files()}
    lost: set[str] = set()
    for meta in metas:
        created = meta.get("created_at")
        if not isinstance(created, str) or len(created) < 7 or created[:7] in kept:
            continue
        segments = meta.get("runtime_segments")
        ids = [meta.get("session_id"), *(s.get("native_session_id") for s in
               (segments if isinstance(segments, list) else []) if isinstance(s, dict))]
        lost.update(i for i in ids if isinstance(i, str) and i)
    return frozenset(lost)
