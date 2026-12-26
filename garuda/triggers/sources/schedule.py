"""Schedules: at a time of day, or every so often.

``at`` is the computer's local time. Its key is the local date and time, so a
time that daylight saving repeats runs once, on its first pass, and a computer
that changes time zone does not run the same day twice. A time that daylight
saving skips runs once, an hour later by the clock.

``every`` counts real elapsed time on a fixed grid (multiples of the period since
1970, UTC), so its keys need no memory and daylight saving does not move it.

A run found more than :data:`LATE_SEC` after its time was missed: the computer
was asleep or off. All missed runs together give one record, and with
``missed: run_once`` one run.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

from garuda.triggers.sources import Event, Poll, Source

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MISSED = ("skip", "run_once")
#: A tick this late still counts as on time: ticks run every minute, one at a time.
LATE_SEC = 300
_UNITS = {"m": 60, "h": 3600, "d": 86400}
EVERY_SEC = (300, 7 * 86400)


@dataclass(frozen=True)
class Spec:
    missed: str
    minute: int | None = None  # of the day, for ``at``
    days: tuple[int, ...] = ()
    every: int | None = None  # seconds


@dataclass(frozen=True)
class _Slot:
    at: float
    key: str


class ScheduleSource(Source):
    name = "schedule"

    def parse(self, raw) -> Spec:
        if not isinstance(raw, dict):
            raise ValueError('must be a mapping such as {at: "09:00"} or {every: 6h}')
        unknown = sorted(str(k) for k in raw if k not in ("at", "days", "every", "missed"))
        if unknown:
            raise ValueError(f"unknown key(s) {', '.join(unknown)}; use at, days, every, missed")
        if ("at" in raw) == ("every" in raw):
            raise ValueError("set exactly one of at and every")
        missed = raw.get("missed", "skip")
        if missed not in MISSED:
            raise ValueError(f"missed must be one of {', '.join(MISSED)}")
        if "every" in raw:
            if "days" in raw:
                raise ValueError("days goes with at, not with every")
            match = re.fullmatch(r"([1-9][0-9]{0,4})([mhd])", str(raw["every"]))
            seconds = int(match[1]) * _UNITS[match[2]] if match else 0
            if not EVERY_SEC[0] <= seconds <= EVERY_SEC[1]:
                raise ValueError("every must be a time such as 30m, 6h or 1d, from 5m to 7d")
            return Spec(missed, every=seconds)
        # Unquoted 10:30 is the number 630 in YAML, so only text is accepted.
        at = raw["at"]
        match = re.fullmatch(r"([01][0-9]|2[0-3]):([0-5][0-9])", at) if isinstance(at, str) else None
        if match is None:
            raise ValueError('at must be a 24-hour time in quotes, such as "09:00"')
        days = raw.get("days", list(DAYS))
        if (not isinstance(days, list) or not days or len(set(map(str, days))) != len(days)
                or any(day not in DAYS for day in days)):
            raise ValueError(f"days must be a list of different days from {', '.join(DAYS)}")
        return Spec(missed, minute=int(match[1]) * 60 + int(match[2]),
                    days=tuple(sorted(DAYS.index(day) for day in days)))

    def describe(self, spec: Spec) -> str:
        if spec.every:
            unit = next(u for u in "dhm" if spec.every % _UNITS[u] == 0)
            return f"every {spec.every // _UNITS[unit]}{unit}"
        days = "every day" if len(spec.days) == 7 else ", ".join(DAYS[d] for d in spec.days)
        return f"at {spec.minute // 60:02d}:{spec.minute % 60:02d} {days}"

    def baseline(self, spec: Spec, now: float) -> dict:
        return {"after": now}

    def poll(self, spec: Spec, state: dict | None, now: float) -> Poll:
        after = (state or {}).get("after")
        if isinstance(after, bool) or not isinstance(after, (int, float)) or after > now:
            # New, or the clock was set back. Start again from now: times that come
            # round a second time keep their key, so they do not run twice.
            return Poll(state=self.baseline(spec, now))
        count, first, last, previous = _due(spec, after, now)
        if last is None:
            return Poll(state=state)
        events = []
        on_time = now - last.at <= LATE_SEC
        missed, newest = (count - 1, previous) if on_time else (count, last)
        if on_time:
            events.append(Event(last.key, f"scheduled for {_local(last.at)}"))
        elif spec.missed == "run_once":
            events.append(Event(last.key, f"catching up: {_runs(missed, first, last)} missed"))
        if missed and (on_time or spec.missed == "skip"):
            events.insert(0, Event(newest.key, f"{_runs(missed, first, newest)} missed", refused=(
                "missed", "the timer did not run then (was the computer asleep or off?)")))
        return Poll(tuple(events), {"after": last.at})

    def next_run(self, spec: Spec, state: dict | None, now: float) -> float | None:
        if spec.every:
            return (now // spec.every + 1) * spec.every
        today = _dt.datetime.fromtimestamp(now).date()
        slots = (_at(spec, today + _dt.timedelta(days=n)) for n in range(-1, 9))
        return next((slot.at for slot in slots if slot is not None and slot.at > now), None)


def _due(spec: Spec, after: float, now: float):
    """``(count, first, last, the one before last)`` of the slots in ``(after, now]``."""
    if spec.every:
        low, high = int(after // spec.every) + 1, int(now // spec.every)
        slots = [_Slot(n * spec.every, f"every:{spec.every}:{n}") for n in (low, high, high - 1)]
        return (high - low + 1, *slots) if high >= low else (0, None, None, None)
    start = _dt.datetime.fromtimestamp(after).date() - _dt.timedelta(days=1)
    span = (_dt.datetime.fromtimestamp(now).date() - start).days + 2
    found = [slot for n in range(span)
             if (slot := _at(spec, start + _dt.timedelta(days=n))) and after < slot.at <= now]
    if not found:
        return 0, None, None, None
    return len(found), found[0], found[-1], found[-2] if len(found) > 1 else None


def _at(spec: Spec, day: _dt.date) -> _Slot | None:
    if day.weekday() not in spec.days:
        return None
    local = _dt.datetime(day.year, day.month, day.day, spec.minute // 60, spec.minute % 60)
    # fold=0: the first pass of a repeated time, and an hour later for a skipped one.
    return _Slot(local.timestamp(), f"at:{local.isoformat(timespec='minutes')}")


def _local(at: float) -> str:
    return _dt.datetime.fromtimestamp(at).strftime("%Y-%m-%d %H:%M")


def _runs(count: int, first: _Slot, last: _Slot) -> str:
    if count == 1:
        return f"the run of {_local(last.at)} was"
    return f"{count} runs from {_local(first.at)} to {_local(last.at)} were"


SOURCE = ScheduleSource()
