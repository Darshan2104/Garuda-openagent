"""All-time usage figures over the whole ledger, read once (#1272).

The ledger keeps up to 13 months, which can be hundreds of megabytes, so a page must not
read it again on every visit. Its files are append-only: each file's sums are kept in memory
with how far it was read, and only what was added since is read next time. A file that was
replaced or cut is read again from its start, and a pruned month leaves the figures.

"All time" is what the ledger still holds: :func:`figures` returns the date of its first
record, and a page must say that date.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from garuda.observability.ledger import DELTA, KEEP_MONTHS, NATIVE, SNAPSHOT, VERSION, Ledger
from garuda.observability.usage_overview import session_of, tokens_of


@dataclass
class _Group:
    tokens: int = 0
    sessions: set[str] = field(default_factory=set)

    def add(self, tokens: int, session: str) -> None:
        self.tokens += tokens
        self.sessions.add(session)


@dataclass
class _Month:
    identity: tuple[int, int] = (0, 0)
    offset: int = 0
    first: float | None = None
    last: float | None = None
    days: dict[int, _Group] = field(default_factory=dict)
    models: dict[str, _Group] = field(default_factory=dict)
    sessions: set[str] = field(default_factory=set)
    #: Sessions with at least one recorded token count.
    told: set[str] = field(default_factory=set)

    def add(self, record: Any) -> None:
        if not isinstance(record, dict) or record.get("version") != VERSION \
                or record.get("kind") not in (NATIVE, DELTA, SNAPSHOT):
            return
        moment = record.get("time")
        if not isinstance(moment, (int, float)) or isinstance(moment, bool):
            return
        session = session_of(record)
        tokens = None if record["kind"] == SNAPSHOT else tokens_of(record)[0]
        self.first = moment if self.first is None else min(self.first, moment)
        self.last = moment if self.last is None else max(self.last, moment)
        self.sessions.add(session)
        if tokens is not None:
            self.told.add(session)
        self.days.setdefault(int(moment // 86400), _Group()).add(tokens or 0, session)
        if record.get("model"):
            self.models.setdefault(record["model"], _Group()).add(tokens or 0, session)

    def read(self, path: Path) -> None:
        """Take in the whole lines added since the last read."""
        with path.open("rb") as handle:
            stat = os.fstat(handle.fileno())
            if (stat.st_dev, stat.st_ino) != self.identity or stat.st_size < self.offset:
                self.__init__(identity=(stat.st_dev, stat.st_ino))
            handle.seek(self.offset)
            for line in handle:
                if not line.endswith(b"\n"):
                    break  # still being written
                self.offset += len(line)
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                self.add(record)


class UsageHistory:
    """The running sums of one ledger directory; safe to share between threads."""

    def __init__(self, ledger: Ledger):
        self._ledger = ledger
        self._months: dict[str, _Month] = {}
        self._lock = threading.Lock()

    def figures(self, now: float | None = None) -> dict[str, Any]:
        with self._lock:
            paths = {path.name: path for path in self._ledger.files()}
            for name in set(self._months) - set(paths):
                del self._months[name]
            for name, path in paths.items():
                try:
                    self._months.setdefault(name, _Month()).read(path)
                except OSError:
                    self._months.pop(name, None)
            return _figures(list(self._months.values()), time.time() if now is None else now)


def _merged(groups: list[dict]) -> dict:
    out: dict[Any, _Group] = {}
    for group in groups:
        for key, value in group.items():
            into = out.setdefault(key, _Group())
            into.tokens += value.tokens
            into.sessions |= value.sessions
    return out


def _top(groups: dict[Any, _Group], by: str) -> tuple[Any, _Group] | None:
    def size(item: tuple[Any, _Group]) -> tuple:
        tokens, sessions = item[1].tokens, len(item[1].sessions)
        return (tokens, sessions) if by == "tokens" else (sessions, tokens)

    return max(sorted(groups.items()), key=size, default=None)


def _figures(months: list[_Month], now: float) -> dict[str, Any]:
    days = _merged([m.days for m in months])
    if not days:
        return {"since": None, "keep_months": KEEP_MONTHS, "sessions": 0}
    models = _merged([m.models for m in months])
    sessions = set().union(*(m.sessions for m in months))
    told = set().union(*(m.told for m in months))
    first = min(m.first for m in months if m.first is not None)
    # The same rule as the page's lead: tokens rank days and models only when most sessions
    # recorded some.
    by = "tokens" if 2 * len(told) >= len(sessions) else "sessions"
    busiest, model = _top(days, by), _top(models, by)
    today = max(int(now // 86400), max(days))
    return {
        "since": datetime.fromtimestamp(first, timezone.utc).strftime("%Y-%m-%d"),
        "keep_months": KEEP_MONTHS, "ranked_by": by,
        "sessions": len(sessions), "sessions_without_tokens": len(sessions - told),
        "tokens": sum(d.tokens for d in days.values()) if told else None,
        "busiest_day": {"date": date.fromordinal(date(1970, 1, 1).toordinal() + busiest[0]).isoformat(),
                        "tokens": busiest[1].tokens if told else None,
                        "sessions": len(busiest[1].sessions)},
        "top_model": {"model": model[0], "tokens": model[1].tokens if told else None,
                      "sessions": len(model[1].sessions)} if model else None,
        "days_with_work": len(days), "days": today - min(days) + 1,
    }


_HISTORIES: dict[Path, UsageHistory] = {}
_HISTORIES_LOCK = threading.Lock()


def history(ledger: Ledger | None = None) -> UsageHistory:
    """The process's one history of ``ledger``'s directory."""
    ledger = ledger or Ledger()
    with _HISTORIES_LOCK:
        return _HISTORIES.setdefault(ledger.root, UsageHistory(ledger))
