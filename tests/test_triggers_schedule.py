"""When a schedule is due: daylight saving, a sleeping computer, a changed clock (#1279).

The clock is a number passed in; the time zone is the process's own, set per test.
"""

import datetime as dt
import itertools
import time
from zoneinfo import ZoneInfo

import pytest

from garuda.triggers import sources
from garuda.triggers.sources.schedule import LATE_SEC, SOURCE

NEW_YORK = "America/New_York"


@pytest.fixture
def zone(monkeypatch):
    def use(name):
        monkeypatch.setenv("TZ", name)
        time.tzset()

    use(NEW_YORK)
    yield use
    monkeypatch.undo()
    time.tzset()


def at(text, tz=NEW_YORK, fold=0) -> float:
    return dt.datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz), fold=fold).timestamp()


def ticks(spec, start: float, end: float, *, step=60, asleep=(), state=None):
    """Every event a tick a minute finds, as ``(clock, event)``; none runs while asleep."""
    state = state or SOURCE.baseline(spec, start)
    found, now = [], start
    while now <= end:
        if not any(a <= now < b for a, b in asleep):
            poll = SOURCE.poll(spec, state, now)
            state = poll.state
            found += [(now, event) for event in poll.events]
        now += step
    return found


def runs(found):
    return [(now, event) for now, event in found if event.refused is None]


def test_a_daily_time_runs_once_a_day_on_its_days(zone):
    spec = SOURCE.parse({"at": "09:00", "days": ["mon", "fri"]})
    found = ticks(spec, at("2026-12-20T00:00"), at("2026-12-27T00:00"))
    assert [(e.key, now) for now, e in found] == [
        ("at:2026-12-21T09:00", at("2026-12-21T09:00")),
        ("at:2026-12-25T09:00", at("2026-12-25T09:00"))]
    assert SOURCE.describe(spec) == "at 09:00 mon, fri"
    assert SOURCE.next_run(spec, None, at("2026-12-21T09:00")) == at("2026-12-25T09:00")


def test_a_time_daylight_saving_skips_runs_once(zone):
    # 2026-03-08 02:00 -> 03:00 in New York: 02:30 does not exist.
    spec = SOURCE.parse({"at": "02:30"})
    found = ticks(spec, at("2026-03-07T12:00"), at("2026-03-09T12:00"))
    assert [e.key for _, e in found] == ["at:2026-03-08T02:30", "at:2026-03-09T02:30"]
    assert found[0][0] == at("2026-03-08T03:30")
    assert all(e.refused is None for _, e in found)


def test_a_time_daylight_saving_repeats_runs_once(zone):
    # 2026-11-01 02:00 -> 01:00 in New York: 01:30 comes twice.
    spec = SOURCE.parse({"at": "01:30"})
    found = ticks(spec, at("2026-10-31T12:00"), at("2026-11-02T00:00"))
    assert [e.key for _, e in found] == ["at:2026-11-01T01:30"]
    assert found[0][0] == at("2026-11-01T01:30", fold=0)


def test_the_hours_around_a_change_keep_their_wall_clock_time(zone):
    spec = SOURCE.parse({"at": "09:00"})
    for start, day in (("2026-03-07T12:00", "2026-03-08"), ("2026-10-31T12:00", "2026-11-01")):
        ((now, _),) = ticks(spec, at(start), at(f"{day}T23:00"))
        assert now == at(f"{day}T09:00")


def test_every_counts_real_time_across_a_change(zone):
    spec = SOURCE.parse({"every": "6h"})
    found = ticks(spec, at("2026-10-31T00:00"), at("2026-11-02T00:00"))
    times = [now for now, _ in found]
    assert len(times) == 8 and {b - a for a, b in itertools.pairwise(times)} == {6 * 3600}
    assert len({e.key for _, e in found}) == 8


def test_a_sleeping_computer_skips_the_run_and_records_it(zone):
    spec = SOURCE.parse({"at": "09:00"})
    asleep = [(at("2026-12-21T08:00"), at("2026-12-21T11:00"))]
    ((now, event),) = ticks(spec, at("2026-12-21T00:00"), at("2026-12-21T23:00"), asleep=asleep)
    assert now == at("2026-12-21T11:00") and event.refused[0] == "missed"


def test_a_long_sleep_gives_one_record_or_one_run_never_a_pile(zone):
    asleep = [(at("2026-12-01T00:00"), at("2026-12-11T12:00"))]
    window = (at("2026-11-30T12:00"), at("2026-12-11T20:00"))
    for raw, key in (({"at": "09:00"}, "at:2026-12-11T09:00"), ({"every": "30m"}, None)):
        ((_, skipped),) = [f for f in ticks(SOURCE.parse(raw), *window, asleep=asleep)
                           if f[1].refused]
        assert "runs from" in skipped.summary and (key is None or skipped.key == key)
    # Ten days asleep at half an hour each, and only the run due on waking starts then.
    woke = [f for f in runs(ticks(SOURCE.parse({"every": "30m"}), *window, asleep=asleep))
            if f[0] == at("2026-12-11T12:00")]
    assert len(woke) == 1
    caught = ticks(SOURCE.parse({"at": "09:00", "missed": "run_once"}), *window, asleep=asleep)
    ((now, event),) = [f for f in caught if f[0] >= at("2026-12-11T12:00")]
    assert event.refused is None and event.key == "at:2026-12-11T09:00"
    assert "11 runs from 2026-12-01 09:00" in event.summary


def test_a_tick_a_little_late_still_runs(zone):
    spec = SOURCE.parse({"at": "09:00"})
    state = {"after": at("2026-12-21T08:00")}
    late = SOURCE.poll(spec, state, at("2026-12-21T09:00") + LATE_SEC)
    assert late.events[0].refused is None
    missed = SOURCE.poll(spec, state, at("2026-12-21T09:00") + LATE_SEC + 1)
    assert missed.events[0].refused[0] == "missed"


def test_a_new_trigger_does_not_run_or_miss_what_is_past(zone):
    spec = SOURCE.parse({"at": "09:00", "missed": "run_once"})
    poll = SOURCE.poll(spec, None, at("2026-12-21T15:00"))
    assert poll.events == () and poll.state == {"after": at("2026-12-21T15:00")}
    assert SOURCE.poll(spec, poll.state, at("2026-12-21T15:01")).events == ()


def test_a_clock_set_back_gives_the_same_key_again_and_a_clock_set_forward_no_pile(zone):
    spec = SOURCE.parse({"at": "09:00"})
    first = SOURCE.poll(spec, {"after": at("2026-12-21T08:00")}, at("2026-12-21T09:01"))
    back = SOURCE.poll(spec, first.state, at("2026-12-21T08:30"))
    assert back.events == ()
    again = SOURCE.poll(spec, back.state, at("2026-12-21T09:00"))
    assert [e.key for e in again.events] == [e.key for e in first.events]
    year = SOURCE.poll(spec, first.state, at("2027-12-21T12:00"))
    assert len(year.events) == 1 and year.events[0].refused[0] == "missed"
    # And when that year was a mistake, the schedule goes on from the corrected clock.
    fixed = SOURCE.poll(spec, year.state, at("2026-12-21T10:00"))
    assert SOURCE.poll(spec, fixed.state, at("2026-12-22T09:00")).events[0].refused is None


def test_flying_west_does_not_run_the_same_day_twice(zone):
    spec = SOURCE.parse({"at": "09:00"})
    first = SOURCE.poll(spec, {"after": at("2026-12-21T08:00")}, at("2026-12-21T09:00"))
    zone("America/Los_Angeles")
    second = SOURCE.poll(spec, first.state, at("2026-12-21T09:00", "America/Los_Angeles"))
    assert [e.key for e in second.events] == [e.key for e in first.events]


@pytest.mark.parametrize("raw,message", [
    ("09:00", "must be a mapping"),
    ({}, "exactly one of at and every"),
    ({"at": "09:00", "every": "6h"}, "exactly one of at and every"),
    ({"at": 630}, "in quotes"),  # YAML reads an unquoted 10:30 as 630
    ({"at": "9:00"}, "24-hour time"),
    ({"at": "24:00"}, "24-hour time"),
    ({"at": "09:00", "days": ["monday"]}, "days must be"),
    ({"at": "09:00", "days": []}, "days must be"),
    ({"at": "09:00", "days": ["mon", "mon"]}, "days must be"),
    ({"every": "6h", "days": ["mon"]}, "days goes with at"),
    ({"every": "1m"}, "from 5m to 7d"),
    ({"every": "8d"}, "from 5m to 7d"),
    ({"every": 6}, "every must be"),
    ({"at": "09:00", "missed": "all"}, "missed must be"),
    ({"at": "09:00", "cron": "* * * * *"}, "unknown key(s) cron"),
])
def test_a_bad_schedule_is_refused(raw, message):
    with pytest.raises(ValueError) as refused:
        SOURCE.parse(raw)
    assert message in str(refused.value)


def test_a_source_is_found_by_its_file_name():
    assert "schedule" in sources.names()
    assert all(sources.get(name).name == name for name in sources.names())
    with pytest.raises(ValueError, match="unknown source 'cron'"):
        sources.get("cron")
