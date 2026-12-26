"""Usage of external harnesses: their own cost figure counted once, and proved turns' tokens (#1271).

``claude-0.110.1-turns.json`` is one real Claude Code session: two turns in one adapter
process and two more after ``session/load`` in a new one. It is played through the real
normalizer, the real recorder and the dashboard's route.
"""

import json
from pathlib import Path

import pytest

from garuda.acp import protocol
from garuda.acp.normalize import AcpNormalizer
from garuda.core.sessions import SessionStore
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.wire import Request
from garuda.observability import acp_usage, reported_cost, usage
from garuda.observability import ledger as ledger_module
from garuda.observability.ledger import Ledger
from garuda.runtime.events import RuntimeEvent, RuntimeEventKind
from tests.planted_bugs import Fault, assert_catches

CAPTURE = json.loads((Path(__file__).parent / "fixtures" / "usage" / "claude-0.110.1-turns.json")
                     .read_text(encoding="utf-8"))
TURNS = CAPTURE["turns"]
VERSION = CAPTURE["adapter_version"]
DAY = 86400.0
NOW = 1_790_000_000.0


# --- the evidence -------------------------------------------------------------------------


def test_the_captured_cost_runs_on_and_the_tokens_are_per_turn():
    """Each turn's rise in cost is exactly its own tokens at Haiku's rates, in the loaded
    process too. That holds only if cost is a running total and the counts are per turn."""
    rates = {"inputTokens": 0.1e-6, "outputTokens": 0.5e-6, "cachedInputTokens": 0.01e-6,
             "cachedWriteTokens": 0.2e-6}
    before = 0.0
    assert [t["process"] for t in TURNS] == [1, 1, 2, 2]
    for turn in TURNS:
        cost = turn["usage_updates"][-1]["cost"]["amount"]
        (row,) = turn["response"]["_meta"]["quota"]["model_usage"]
        assert cost - before == pytest.approx(
            sum(row["token_count"][k] * rate for k, rate in rates.items()), abs=1e-12)
        before = cost
        counts, mine = turn["response"]["usage"], row["token_count"]
        assert counts["cachedReadTokens"] == mine["cachedInputTokens"]
        assert counts["cachedWriteTokens"] == mine["cachedWriteTokens"]


def test_only_the_captured_version_is_proved():
    assert acp_usage.PROVED == {("claude", VERSION): "per_turn"}


# --- playing the capture ----------------------------------------------------------------


def events_of(turns, session_id, tenure):
    """What one adapter process's turns become, as :class:`AcpRuntime` emits them."""
    normalizer, out = AcpNormalizer(session_id), []
    for turn in turns:
        number = normalizer.new_turn()
        out.append(RuntimeEvent(RuntimeEventKind.OUTBOUND_PROMPT, session_id, number, 0,
                                {"agent_segment": {"id": tenure}}))
        for update in turn["usage_updates"]:
            out += normalizer.feed(update)
        response = turn["response"]
        out += normalizer.finish(response["stopReason"],
                                 turn_usage=protocol.turn_usage_fields(response.get("usage")))
    return out


def settle(store, sid, turns, *, tenure, native="native-1", version=VERSION, begin=True):
    if begin:
        store.begin(sid, task="external", model="acp:claude", agent="claude", workspace="/tmp")
    usage.record_turn_acp_usage(store, sid, events_of(turns, sid, tenure), runtime_id="claude",
                                adapter_version=version, segment=native)


def api(store, query="range=7d"):
    from urllib.parse import parse_qs

    ctx = DashboardContext(port=8787, token="t", store=store)
    response = dispatch(Request(method="GET", path="/api/usage", query=parse_qs(query),
                                headers={"host": "127.0.0.1:8787", TOKEN_HEADER: "t"}), ctx)
    assert response.status == 200, response.body
    return json.loads(response.body)


@pytest.fixture
def store(tmp_path):
    return SessionStore(root=tmp_path / "sessions")


def test_a_claude_only_session_has_its_reported_cost_and_tokens(store):
    settle(store, "s1", TURNS[:2], tenure="p1")
    stats = api(store)
    reported = stats["reported_cost"]
    assert (reported["state"], reported["known_usd"], reported["sessions"]) == ("known", 0.00300204, 1)
    assert reported["label"] == "reported by the harness"
    (row,) = reported["by_session"]
    assert (row["session_id"], row["harness"], row["adapter_version"], row["models"]) == (
        "s1", "claude", VERSION, ["claude-haiku-5-5"])
    # Kept apart: the metered cost of these turns is unknown, not the harness's figure.
    measures = stats["measures"]
    assert measures["cost"] == {"state": "unknown", "known_usd": None, "unpriced_records": 2}
    # 23741 + 24675, by hand from the capture; 12219 + 23735 of them read from the cache.
    assert (measures["acp_turns"], measures["total_tokens"], measures["tokens_state"]) == (2, 48416, "known")
    assert (measures["input_tokens"], measures["output_tokens"]) == (48325, 91)
    assert (measures["cache_read_tokens"], measures["cache_read_unknown"]) == (35954, 0)
    assert measures["cache_hit_rate"] == round(35954 / 48325, 6)


def test_a_flow_steps_turns_keep_their_role_and_origin(store):
    store.begin("s1", task="t", model="acp:claude", agent="claude", workspace="/tmp")
    store.update_meta("s1", {"role": {"name": "coder"}, "flow_step": {"step": "build", "attempt": 1}})
    settle(store, "s1", TURNS[:1], tenure="p1", begin=False)
    stats = api(store)
    assert [r["role"] for r in stats["by_role"]] == ["coder"]
    assert [r["origin"] for r in stats["by_origin"]] == ["flow"]


# --- resumed and multi-segment sessions -----------------------------------------------------


def resumed_elsewhere(root):
    """Garuda session s2 loads the harness session s1 used: 0.00464184 in all, never 0.00764388."""
    store = SessionStore(root=root / "sessions")
    ledger = usage.Ledger
    usage.Ledger = lambda: Ledger(root / "usage")
    try:
        settle(store, "s1", TURNS[:2], tenure="p1")
        settle(store, "s2", TURNS[2:], tenure="p2")
        settle(store, "s2", TURNS[2:], tenure="p2", begin=False)  # presented twice
    finally:
        usage.Ledger = ledger
    rows = list(Ledger(root / "usage").records())
    out = reported_cost.report(rows, 0, 1e12)
    assert out["known_usd"] == 0.00464184, f"total {out['known_usd']}"
    assert out["state"] == "known"
    by = {r["session_id"]: r for r in out["by_session"]}
    assert (by["s1"]["known_usd"], by["s2"]["known_usd"]) == (0.00300204, 0.0016398)
    assert by["s2"]["running_total_usd"] == 0.00464184
    turns = ledger_module.totals(rows)
    assert (turns["acp_delta_records"], turns["total_tokens"]) == (4, 104487), f"turns {turns}"


def reattached(root):
    """One Garuda session, one harness session, two adapter processes: turn numbers restart."""
    store = SessionStore(root=root / "sessions")
    ledger = usage.Ledger
    usage.Ledger = lambda: Ledger(root / "usage")
    try:
        settle(store, "s1", TURNS[:2], tenure="p1")
        settle(store, "s1", TURNS[2:], tenure="p2", begin=False)
    finally:
        usage.Ledger = ledger
    rows = list(Ledger(root / "usage").records())
    assert reported_cost.report(rows, 0, 1e12)["known_usd"] == 0.00464184
    assert ledger_module.totals(rows)["acp_delta_records"] == 4, "a turn was lost"


def _add_every_snapshot(mp):
    real = reported_cost.readings

    def summed(records, *lost):
        return [{**p, "added_usd": p["cost_usd"]} for p in real(records, *lost)]

    mp.setattr(reported_cost, "readings", summed)


def _turn_number_only(mp):
    real = acp_usage.AcpUsageNormalizer.ingest_turns

    def by_number(self, reports, context):
        for report in reports:
            report.turn_id = report.turn_id.rpartition(":")[2]
        return real(self, reports, context)

    mp.setattr(acp_usage.AcpUsageNormalizer, "ingest_turns", by_number)


@pytest.mark.parametrize("scenario, fault", [
    (resumed_elsewhere, Fault("snapshots-summed", _add_every_snapshot, r"total 0\.0076")),
    (reattached, Fault("turn-id-restarts", _turn_number_only, "a turn was lost")),
], ids=lambda value: getattr(value, "name", ""))
def test_a_resumed_harness_session_is_counted_once(scenario, fault, tmp_path):
    assert_catches(scenario, fault, tmp_path)


def snap(session, native, at, cost=None, *, version="1", adapter="claude", **extra):
    row = {"version": 1, "kind": "acp_usage_snapshot", "key": f"k{at}{session}{native}", "time": at,
           "session_id": session, "harness": adapter, "adapter": adapter,
           "adapter_version": version, "segment": f"{adapter}:{version}:{native}", **extra}
    return row if cost is None else {**row, "cost_usd": cost}


def report(rows, start=0.0, end=1e12):
    return reported_cost.report(rows, start, end)


def test_the_segments_of_one_session_add_up():
    rows = [snap("s", "n1", 1, 0.10), snap("s", "n1", 2, 0.30), snap("s", "n2", 3, 0.05)]
    out = report(rows)
    assert (out["state"], out["known_usd"], out["sessions"]) == ("known", 0.35, 1)
    assert out["by_session"][0]["harness_sessions"] == 2


def test_an_adapter_upgrade_does_not_start_the_count_again():
    rows = [snap("s", "n1", 1, 0.30, version="1"), snap("s", "n1", 2, 0.40, version="2")]
    assert report(rows)["known_usd"] == 0.40
    assert usage.reported_usage("s", records=rows)["cost_usd"] == 0.40


def test_cost_from_before_the_range_stays_out_of_it():
    rows = [snap("s", "n", NOW - 9 * DAY, 0.50), snap("s", "n", NOW - DAY, 0.70)]
    out = report(rows, NOW - 7 * DAY, NOW)
    assert out["known_usd"] == 0.20
    assert out["by_session"][0]["running_total_usd"] == 0.70
    assert [d["known_usd"] for d in report(rows)["daily"]] == [0.50, 0.20]


def test_a_figure_that_goes_down_adds_nothing_and_says_so():
    out = report([snap("s", "n", 1, 0.50), snap("s", "n", 2, 0.10), snap("s", "n", 3, 0.60)])
    assert (out["state"], out["known_usd"], out["sessions_unknown"]) == ("partial", 0.60, 1)


def test_every_table_adds_up_to_the_total():
    rows = [snap("a", "n1", NOW - 3 * DAY, 0.1, model="m1", project_id="p1"),
            snap("b", "n1", NOW - DAY, 0.4, model="m2", project_id="p1"),
            snap("c", "n2", NOW - DAY, 0.2, adapter="other", project_id="p2")]
    out = report(rows)
    assert out["known_usd"] == 0.6
    for table in ("harness_model", "daily", "by_project", "by_session"):
        assert round(sum(r["known_usd"] for r in out[table]), 8) == 0.6, table


def test_two_steps_that_share_a_harness_session_are_totalled_once():
    from garuda.flows.trajectory import steps_reported_usage

    view = {"steps": [{"attempts": [{"session_id": "a"}, {"session_id": "b"}]}]}
    total = steps_reported_usage(view, [snap("a", "n", 1, 0.3), snap("b", "n", 2, 0.5),
                                        snap("x", "other", 3, 9.0)])
    assert (total["cost_usd"], total["reporting_sessions"]) == (0.5, 2)


# --- missing figures ------------------------------------------------------------------------


def test_a_session_without_a_cost_is_unknown_never_zero():
    out = report([snap("s", "n", 1, context_used=5)])
    assert (out["state"], out["known_usd"], out["sessions_unknown"]) == ("unknown", None, 1)
    assert out["by_session"][0]["known_usd"] is None and out["by_session"][0]["running_total_usd"] is None
    mixed = report([snap("s", "n", 1, context_used=5), snap("t", "m", 2, 0.2)])
    assert (mixed["state"], mixed["known_usd"], mixed["sessions_unknown"]) == ("partial", 0.2, 1)
    nothing = report([])
    assert (nothing["state"], nothing["known_usd"]) == ("none", None)


def test_a_zero_from_claude_code_is_a_crash_not_a_free_run():
    assert report([snap("s", "n", 1, 0)])["state"] == "unknown"
    assert report([snap("s", "n", 1, 0, adapter="other")])["known_usd"] == 0


def test_a_cost_followed_by_an_unpriced_report_is_kept_as_partial(store):
    """A turn that died after its last cost report keeps that cost, marked incomplete."""
    died = {"usage_updates": TURNS[1]["usage_updates"][:1], "response": {"stopReason": "cancelled"}}
    settle(store, "s1", [TURNS[0], died], tenure="p1")
    stats = api(store)
    assert (stats["reported_cost"]["state"], stats["reported_cost"]["known_usd"]) == ("partial", 0.00242729)
    assert usage.reported_usage("s1")["cost_complete"] is False
    # Its tokens are unknown too, so the range's sum is partial, not complete.
    assert (stats["measures"]["tokens_state"], stats["measures"]["tokens_unknown"]) == ("partial", 1)
    assert stats["measures"]["cache_read_unknown"] == 1


def test_zero_or_odd_token_counts_are_no_counts():
    real = TURNS[0]["response"]["usage"]
    assert protocol.turn_usage_fields(real)["total_tokens"] == 23741
    # The recorded cancelled turn: it cost $0.0024 and its response says 0 everywhere.
    assert protocol.turn_usage_fields({k: 0 for k in real}) == {}
    for bad in (None, [], {}, {**real, "inputTokens": -1}, {**real, "totalTokens": "9"},
                {**real, "outputTokens": True}):
        assert protocol.turn_usage_fields(bad) == {}, bad
    fields = protocol.turn_usage_fields({**real, "totalTokens": 5})
    assert acp_usage.turn_counters(fields) == {}  # does not add up: meaning unknown


def test_an_unproved_version_records_no_turn_tokens(store):
    settle(store, "s1", TURNS[:2], tenure="p1", version="0.111.0")
    stats = api(store)
    assert (stats["measures"]["acp_turns"], stats["measures"]["tokens_state"]) == (0, "none")
    assert stats["reported_cost"]["known_usd"] == 0.00300204


def test_cache_reads_nobody_reported_are_unknown():
    from garuda.core import usage_stats

    def call(key, **fields):
        return {"kind": "native_model_call", "key": key, "time": NOW - 1, "harness": "native",
                "input_tokens": 100, "output_tokens": 1, **fields}

    def measured(*rows):
        return usage_stats.stats(rows, "24h", NOW)["measures"]

    blank = measured(call("a"))
    assert (blank["cache_read_tokens"], blank["cache_read_unknown"], blank["cache_hit_rate"]) == (None, 1, None)
    mixed = measured(call("a"), call("b", cache_tokens=40), call("c", cache_tokens=0))
    assert (mixed["cache_read_tokens"], mixed["cache_read_unknown"], mixed["cache_hit_rate"]) == (40, 1, 0.2)
    # Read more than was sent: this provider counts its cache apart from the input.
    assert measured(call("a", cache_tokens=500))["cache_hit_rate"] is None


# --- cost from long before the range --------------------------------------------------------


def _recent(*ages_and_costs, session="s1", native="n1", **extra):
    """Snapshots of one harness session, each ``age`` days before the real now."""
    import time

    now = time.time()
    return [snap(session, native, now - age * DAY, cost, **extra) for age, cost in ages_and_costs]


def test_a_range_counts_only_what_a_session_added_in_it(store):
    Ledger().append_many(_recent((40, 5.00), (20, 5.70)))
    stats = api(store, "range=30d")
    assert stats["reported_cost"]["known_usd"] == 0.70
    assert stats["reported_cost"]["state"] == "known"
    assert stats["overview"]["reported"]["known_usd"] == 0.70


def an_old_baseline(root):
    """A session's earlier figure is found in any month the ledger keeps, and again after the
    month's file changed; other sessions of that month do not matter."""
    from garuda.observability import reported_baseline

    ledger, since = Ledger(root / "usage"), NOW - 31 * DAY
    ledger.append_many([snap("a", "n1", NOW - 390 * DAY, 4.0), snap("b", "n1", NOW - 389 * DAY, 5.0),
                        snap("x", "other", NOW - 389 * DAY, 90.0), snap("c", "n1", NOW - DAY, 5.7)])

    def known():
        records, earlier = reported_baseline.read(ledger, since)
        assert [r["session_id"] for r in records] == ["c"]
        return report(earlier + records, since, NOW)["known_usd"]

    assert known() == 0.7, "old cost counted again"
    ledger.append(snap("b", "n1", NOW - 388 * DAY, 5.2))
    assert known() == 0.5, "stale month"


def _no_baseline(mp):
    from garuda.observability import reported_baseline

    real = reported_baseline.read
    mp.setattr(reported_baseline, "read", lambda ledger, since: (real(ledger, since)[0], []))


def _month_read_once(mp):
    from garuda.observability import reported_baseline

    real, seen = reported_baseline._month, {}
    mp.setattr(reported_baseline, "_month", lambda path: seen.setdefault(path, real(path)))


@pytest.mark.parametrize("fault", [Fault("no-baseline", _no_baseline, "old cost counted again"),
                                   Fault("stale-month", _month_read_once, "stale month")],
                         ids=lambda fault: fault.name)
def test_an_earlier_figure_is_found_however_old(fault, tmp_path):
    assert_catches(an_old_baseline, fault, tmp_path)


def test_an_older_month_is_parsed_once_and_only_when_it_can_matter(tmp_path, monkeypatch):
    from garuda.observability import reported_baseline

    ledger, parsed, real = Ledger(tmp_path / "usage"), [], json.loads
    ledger.append_many([snap("a", "n1", NOW - 90 * DAY, 4.0), snap("a", "n1", NOW - DAY)])
    monkeypatch.setattr(reported_baseline.json, "loads",
                        lambda text: parsed.append(text) or real(text))
    old = lambda: sum(b"4.0" in text for text in parsed if isinstance(text, bytes))  # noqa: E731
    reported_baseline.read(ledger, NOW - 31 * DAY)
    assert old() == 0  # nothing in the range reported a cost
    ledger.append(snap("a", "n1", NOW - 2 * DAY, 4.5))
    parsed.clear()
    for _ in range(3):
        records, earlier = reported_baseline.read(ledger, NOW - 31 * DAY)
        assert (len(records), [r["cost_usd"] for r in earlier]) == (2, [4.0])
    assert old() == 1


@pytest.mark.parametrize("resumed_in", ["s1", "s2"])
def test_a_session_whose_start_was_pruned_is_partial_not_counted_in_full(store, resumed_in):
    """Its first figure left cannot be split into old and new; what it adds later can."""
    from datetime import datetime, timedelta, timezone

    from garuda.runtime.session import RuntimeSegment

    segment = RuntimeSegment(runtime_id="claude", kind="acp", native_session_id="n1")
    store.begin("s1", task="t", model="acp:claude", agent="claude", workspace="/tmp",
                runtime_segment=segment)
    begun = datetime.now(timezone.utc) - timedelta(days=430)
    store.update_meta("s1", {"created_at": begun.isoformat()})
    ledger = Ledger()
    ledger.append_many(_recent((430, 5.00)))
    assert len(ledger.prune()) == 1
    ledger.append_many(_recent((3, 5.70), session=resumed_in))
    reported = api(store)["reported_cost"]
    assert (reported["state"], reported["known_usd"]) == ("unknown", None)
    assert reported["by_session"][0]["running_total_usd"] == 5.70
    ledger.append_many(_recent((2, 5.90), session=resumed_in) + _recent((1, 1.0), session="new", native="n9"))
    stats = api(store)
    for figure in (stats["reported_cost"], stats["overview"]["reported"]):
        assert (figure["state"], figure["known_usd"]) == ("partial", 1.2)
