"""What the Usage page shows at a glance (#1272): which figure may lead, the split, limits
from recorded readings only, and all-time figures over a ledger that is read once."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from garuda.core.sessions import SessionStore
from garuda.interfaces.web import usage_limits
from garuda.interfaces.web.http import STATIC_DIR
from garuda.interfaces.web.routes import DashboardContext, dispatch
from garuda.interfaces.web.security import TOKEN_HEADER
from garuda.interfaces.web.wire import Request
from garuda.observability import usage_history, usage_overview
from garuda.observability.ledger import Ledger
from garuda.observability.limits import LimitObservation, LimitStore, Window
from garuda.runtime.session_state import finished, started
from tests.planted_bugs import Fault, assert_catches

NOW = 1_790_000_000.0
DAY = 86400.0
WEEK = (NOW - 7 * DAY, NOW)


def native(key, session, *, ago=100.0, tokens=1000, cost=0.5, model="q/coder", **extra):
    counts = {} if tokens is None else {"input_tokens": tokens - 100, "output_tokens": 100,
                                        "total_tokens": tokens}
    return {"version": 1, "kind": "native_model_call", "key": f"n:{key}", "time": NOW - ago,
            "session_id": session, "harness": "native", "model": model, **counts,
            **({} if cost is None else {"cost_usd": cost}), **extra}


def snapshot(key, session, *, ago=100.0, cost=None, harness="codex", model="gpt-codex", **extra):
    return {"version": 1, "kind": "acp_usage_snapshot", "key": f"s:{key}", "time": NOW - ago,
            "session_id": session, "harness": harness, "adapter": harness, "adapter_version": "1.0.0",
            "segment": f"{harness}:1.0.0:{session}", "model": model,
            **({} if cost is None else {"cost_usd": cost}), **extra}


def turn(key, session, *, ago=100.0, tokens=5000, model="claude-x"):
    return {"version": 1, "kind": "acp_usage_delta", "key": f"d:{key}", "time": NOW - ago,
            "session_id": session, "harness": "claude", "adapter": "claude", "model": model,
            "adapter_version": "1.0.0", **({} if tokens is None else {
                "input_tokens": tokens, "output_tokens": 0, "total_tokens": tokens})}


# --- which figure leads --------------------------------------------------------------------


@pytest.mark.parametrize(("records", "lead"), [
    ([], "none"),
    ([native(1, "a")], "tokens"),
    ([turn(1, "a"), snapshot(1, "a", cost=0.4, harness="claude")], "tokens"),
    # A Claude Code whose turns are not metered: its cost is all that is known.
    ([snapshot(1, "a", cost=0.4, harness="claude")], "reported"),
    # One small native session among three that reported no tokens must not lead with tokens.
    ([native(1, "n", cost=None)] + [snapshot(i, f"c{i}", cost=2.0, harness="claude") for i in range(3)],
     "reported"),
    ([native(1, "n"), native(2, "m", tokens=None), native(3, "o", tokens=None)], "metered"),
    # Codex reports neither: the only fact is that it ran.
    ([snapshot(1, "a"), snapshot(2, "b")], "sessions"),
    # Few tokens known and no cost at all: tokens, which the page marks as not complete.
    ([native(1, "n", cost=None), snapshot(1, "a"), snapshot(2, "b")], "tokens"),
])
def test_the_lead_is_a_figure_most_sessions_reported(records, lead):
    assert usage_overview.overview(records, *WEEK)["lead"] == lead


def test_metered_and_reported_cost_stay_apart_and_gaps_are_counted():
    records = [native(1, "n", cost=0.5), native(2, "n", cost=None, tokens=None),
               turn(1, "c"), snapshot(1, "c", cost=0.3, harness="claude", model="claude-x"),
               snapshot(2, "c", ago=50, cost=0.7, harness="claude", model="claude-x"), snapshot(3, "x")]
    o = usage_overview.overview(records, *WEEK)
    assert o["metered"] == {"state": "partial", "known_usd": 0.5, "unpriced_records": 1}
    assert o["reported"]["known_usd"] == 0.7 and o["reported"]["state"] == "partial"
    assert o["sessions"] == 3
    assert o["tokens"] == {"state": "partial", "known": 6000, "sessions_none": 1, "sessions_partial": 1}
    by_model = {m["model"]: m for m in o["models"]}
    assert by_model["gpt-codex"]["tokens"]["state"] == "unknown"
    assert by_model["gpt-codex"]["tokens"]["known"] is None
    # The harness turn has no price of its own; that is not an unpriced native call.
    assert by_model["claude-x"]["metered"]["state"] == "none"
    assert by_model["claude-x"]["tokens"]["state"] == "known"


def test_buckets_and_models_add_up_to_the_total():
    records = [native(i, f"s{i % 9}", ago=i * 7000, model=f"p/m{i % 12}") for i in range(86)]
    for window, step in ((WEEK, 86400), ((NOW - DAY, NOW), 3600)):
        o = usage_overview.overview(records, *window)
        assert o["bucket_seconds"] == step
        assert o["tokens"]["known"] == sum(b["tokens"]["known"] or 0 for b in o["buckets"])
        assert o["tokens"]["known"] == sum(m["tokens"]["known"] or 0 for m in o["models"])
        assert [b["start"] for b in o["buckets"]] == list(range(
            int(window[0] // step) * step, int(window[1] // step) * step + 1, step))


def test_incomplete_counts_are_a_lower_bound():
    records = [native(1, "a", usage_unknown=["completion_tokens"]),
               {**native(2, "b", tokens=None), "input_tokens": 40}]
    tokens = usage_overview.overview(records, *WEEK)["tokens"]
    assert tokens == {"state": "partial", "known": 1040, "sessions_none": 0, "sessions_partial": 2}


def test_speed_is_the_latest_timed_native_calls():
    records = [native(i, "a", ago=1000 - i, duration_ms=2000) for i in range(60)]
    records += [native("slow", "a", ago=5000, duration_ms=1e9), turn(1, "c"),
                native("failed", "a", ago=1, duration_ms=1e9, outcome="failed"),
                native("untimed", "a", ago=1)]
    assert usage_overview.speed(records) == {"tokens_per_second": 50.0, "records": 50,
                                             "last_at": NOW - 941}
    assert usage_overview.speed([turn(1, "c"), native(1, "a")]) is None


def test_a_small_token_count_leading_is_caught(tmp_path):
    def scenario(_root: Path) -> None:
        records = [native(1, "n", tokens=200, cost=None)] + [
            snapshot(i, f"c{i}", cost=2.0, harness="claude") for i in range(5)]
        lead = usage_overview.overview(records, *WEEK)["lead"]
        assert lead == "reported", f"{lead} leads although 5 of 6 sessions reported no tokens"

    assert_catches(scenario, Fault("tokens always lead", lambda mp: mp.setattr(
        usage_overview, "TOKENS_LEAD_FROM", 0.0), "tokens leads although"), tmp_path)


# --- limits ----------------------------------------------------------------------------------


def _limits(tmp_path, records=(), logins=None, *observations):
    store = LimitStore(tmp_path / "limits", ledger=Ledger(tmp_path / "usage"))
    for observation in observations:
        store.record(observation)
    return {r["harness"]: r for r in usage_limits.limits(list(records), logins or {}, now=NOW, store=store)}


def reading(ago=120.0, *windows, **extra):
    return LimitObservation("codex", "0.163.0", NOW - ago, "codex.account.rateLimits.read",
                            windows=windows, **extra)


def test_limits_show_what_is_left_and_when_it_was_read(tmp_path):
    rows = _limits(tmp_path, [native(1, "n")], {}, reading(
        120, Window("primary", 0.82, NOW + 60, 300), Window("secondary", 0.19, NOW + 9000, 10080)))
    codex = rows["codex"]
    assert [(w["label"], w["left_fraction"]) for w in codex["windows"]] == [("5 hours", 0.18), ("7 days", 0.81)]
    assert codex["age_seconds"] == 120.0 and codex["reason"] is None
    assert rows["native"]["windows"] == [] and "provider" in rows["native"]["reason"]


def test_a_reset_window_drops_its_old_percentage(tmp_path):
    def scenario(root: Path) -> None:
        (row,) = _limits(root, (), {}, reading(9000, Window("primary", 0.9, NOW - 60, 300))).values()
        (window,) = row["windows"]
        assert window["left_fraction"] is None and window["passed"], "an expired reading is shown as current"
        assert "reset since" in row["reason"]

    assert_catches(scenario, Fault("the reset time is ignored", lambda mp: mp.setattr(
        usage_limits, "_reading", _reading_without_resets), "expired reading"), tmp_path)


_real_reading = usage_limits._reading


def _reading_without_resets(harness, store, now):
    return _real_reading(harness, store, 0.0)


def test_a_harness_without_a_percentage_shows_its_status_and_reset(tmp_path):
    records = [snapshot(1, "a", harness="claude", ago=500, rate_limit_status="allowed",
                        rate_limit_type="five_hour", rate_limit_resets_at=int(NOW + 600)),
               snapshot(2, "a", harness="claude", ago=100, rate_limit_status="rejected",
                        rate_limit_type="seven_day", rate_limit_resets_at=int(NOW + 9000))]
    row = _limits(tmp_path, records)["claude"]
    assert [(w["label"], w["status"], w["left_fraction"]) for w in row["windows"]] == [
        ("7 days", "reached", None), ("5 hours", "available", None)]
    later = [{**r, "rate_limit_resets_at": int(NOW - 5)} for r in records]
    row = _limits(tmp_path, later)["claude"]
    assert row["windows"][0]["status"] is None and "reset since" in row["reason"]


def test_a_newer_limit_stop_outranks_an_older_reading(tmp_path):
    stop = {"version": 1, "kind": "limit_event", "key": "l1", "time": NOW - 10, "harness": "codex",
            "reset_at": NOW + 500}
    old = reading(5000, Window("primary", 0.2, NOW + 500, 300))
    assert _limits(tmp_path, [stop], {}, old)["codex"]["windows"][0]["status"] == "reached"
    assert _limits(tmp_path, [{**stop, "time": NOW - 9000}])["codex"]["windows"][0]["left_fraction"] == 0.8
    assert _limits(tmp_path, [{**stop, "reset_at": NOW - 1}])["codex"]["windows"][0]["left_fraction"] == 0.8


def test_an_unreadable_reading_and_a_logout_are_unknown_not_an_error(tmp_path):
    (tmp_path / "limits").mkdir()
    (tmp_path / "limits" / "harness-codex.json").write_text("{torn")
    rows = _limits(tmp_path, [snapshot(1, "a", harness="opencode")], {"opencode": {"state": "logged_out"}})
    assert rows["codex"]["reason"] == "the recorded reading cannot be read"
    assert rows["opencode"]["logged_out"] and "logged out" in rows["opencode"]["reason"]


# --- all time ----------------------------------------------------------------------------------


def write(root: Path, records) -> Ledger:
    ledger = Ledger(root)
    ledger.append_many(records)
    return ledger


def test_history_says_since_when_and_ranks_by_what_is_known(tmp_path):
    records = [native(i, f"s{i}", ago=i * 30 * DAY, tokens=1000 + (5000 if i == 4 else 0)) for i in range(13)]
    figures = usage_history.UsageHistory(write(tmp_path / "a", records)).figures(NOW)
    assert figures["since"] == "2025-09-26" and figures["keep_months"] == 13
    assert figures["ranked_by"] == "tokens" and figures["tokens"] == 18000
    assert figures["busiest_day"] == {"date": "2026-05-24", "tokens": 6000, "sessions": 1}
    assert figures["days_with_work"] == 13 and figures["days"] == 361
    codex = [snapshot(i, f"c{i}", ago=(i // 3) * DAY) for i in range(9)] + [native(1, "n", ago=DAY)]
    figures = usage_history.UsageHistory(write(tmp_path / "b", codex)).figures(NOW)
    assert figures["ranked_by"] == "sessions" and figures["top_model"]["model"] == "gpt-codex"
    assert figures["busiest_day"]["sessions"] == 4 and figures["sessions_without_tokens"] == 9
    assert usage_history.UsageHistory(Ledger(tmp_path / "none")).figures(NOW) == {
        "since": None, "keep_months": 13, "sessions": 0}


def test_history_reads_only_what_was_added(tmp_path, monkeypatch):
    ledger = write(tmp_path, [native(i, f"s{i}", ago=i * 40 * DAY) for i in range(5)])
    history = usage_history.UsageHistory(ledger)
    assert history.figures(NOW)["tokens"] == 5000
    parsed = []
    real = json.loads
    monkeypatch.setattr(usage_history.json, "loads", lambda line: parsed.append(line) or real(line))
    current = ledger.files()[-1]
    with current.open("a") as handle:
        handle.write(json.dumps(native("new", "x", ago=1)) + "\n" + '{"torn')
    assert history.figures(NOW)["tokens"] == 6000 and len(parsed) == 1
    # The torn line is finished by the writer's fence; a cut file is read again; a pruned one goes.
    with current.open("a") as handle:
        handle.write("\n" + json.dumps(native("more", "x", ago=1)) + "\n")
    assert history.figures(NOW)["tokens"] == 7000
    current.write_text(json.dumps(native("only", "y", ago=1)) + "\n")
    assert history.figures(NOW)["tokens"] == 5000
    ledger.files()[0].unlink()
    assert history.figures(NOW)["tokens"] == 4000


def test_a_month_outside_the_range_is_not_read(tmp_path, monkeypatch):
    ledger = write(tmp_path, [native(i, f"s{i}", ago=i * 31 * DAY) for i in range(6)])
    read = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, **kw: read.append(self.name) or real(self, **kw))
    assert len(list(ledger.records(since=NOW - 32 * DAY))) == 2
    assert len(read) == 2
    assert len(list(ledger.records())) == 6
    assert len(list(ledger.records(until=NOW - 32 * DAY))) == 4


# --- the routes ------------------------------------------------------------------------------------


@pytest.fixture
def get(tmp_path, monkeypatch):
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(tmp_path / "home" / "settings.yaml"))
    store = SessionStore(root=tmp_path / "sessions")
    ctx = DashboardContext(port=8787, token="t", store=store)

    def read(path, **query):
        response = dispatch(Request(method="GET", path=path, query={k: [v] for k, v in query.items()},
                                    headers={"host": "127.0.0.1:8787", TOKEN_HEADER: "t"}), ctx)
        assert response.status == 200, response.body
        return json.loads(response.body)

    read.store = store
    return read


def test_opening_the_page_starts_nothing_and_writes_nothing(get, tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError(f"the Usage page started a process: {args}")

    monkeypatch.setattr(subprocess, "Popen", refuse)
    monkeypatch.setattr(subprocess, "run", refuse)
    before = sorted(tmp_path.rglob("*"))
    empty = get("/api/usage", range="7d")
    assert empty["ledger_empty"] is True and empty["overview"]["lead"] == "none"
    assert empty["limits"] == [] and empty["active_sessions"] == 0
    assert get("/api/usage/history")["since"] is None
    assert sorted(tmp_path.rglob("*")) == before


def test_active_sessions_count_a_flow_once_and_leave_out_finished_ones(get):
    for sid, state in (("flow", started()), ("step", started()), ("run", started()),
                       ("done", finished(success=True))):
        get.store.begin(sid, task=sid, model="m", agent="build", workspace="/tmp")
        get.store.update_meta(sid, {"state": state})
    get.store.update_meta("step", {"flow_step": {"flow_session": "flow", "step": "build", "attempt": 1}})
    assert get("/api/usage")["active_sessions"] == 2


# --- the words on the page ----------------------------------------------------------------------------


def test_the_page_words_mark_partial_and_unknown_figures():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is required to execute the shipped Usage view")
    mixed = usage_overview.overview(
        [native(1, "n", cost=None), snapshot(1, "x", model='<img src=x>')] +
        [turn(i, f"c{i}") for i in range(3)], *WEEK)
    many = usage_overview.overview([native(i, f"s{i}", tokens=1000 * (i + 1), model=f"p/m{i}")
                                    for i in range(12)], *WEEK)
    script = r"""
const fs = require("fs"), vm = require("vm");
const context = vm.createContext({sessionStorage: {getItem: () => ""}, location: {hash: ""},
  document: {getElementById: () => null}});
for (const name of ["core.js", "charts.js", "views_usage.js"])
  vm.runInContext(fs.readFileSync(process.argv[1] + "/" + name, "utf8"), context);
const [mixed, many] = JSON.parse(process.argv[2]);
const s = o => ({overview: o, limits: [{harness: "claude", name: "Claude Code"}], active_sessions: 1,
  measures: {native_calls: 1, acp_turns: 3, cache_hit_rate: null, cache_read_unknown: 4}});
const c = context, split = c.usageSplit(s(many));
console.log(JSON.stringify({
  money: [0, 0.004, 0.5, 31.7, 1234567].map(c.usageMoney), tokens: [950, 14.2e6, 999960000].map(c.usageTokens),
  lead: c.usageLeadHtml(s(mixed), "7d"), facts: c.usageFactsHtml(s(mixed)),
  key: c.usageKeyHtml(c.usageSplit(s(mixed)), "Tokens"), chart: c.usageChartSvg(s(mixed), 600),
  parts: split.parts.map(p => [p.name, p.value, p.cls]), bar: c.usageSplitSvg(split, 1000)}));
"""
    result = subprocess.run([node, "-e", script, str(STATIC_DIR), json.dumps([mixed, many])],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out["money"] == ["$0.00", "<$0.01", "$0.50", "$31.70", "$1,234,567"]
    assert out["tokens"] == ["950", "14.2M", "1.0B"]
    assert "Not complete: 1 of 5 sessions reported no tokens." in out["lead"]
    assert "<dt>metered cost</dt><dd data-unknown>unknown</dd>" in out["facts"]
    assert "<dt>read from cache</dt><dd data-unknown>unknown</dd>" in out["facts"]
    assert "<b>not reported</b>, 1 session" in out["key"] and "<img" not in out["key"]
    assert "fig-unknown" in out["chart"] and "NaN" not in out["chart"] + out["bar"]
    # Five models keep a colour of their own; the rest are one part.
    assert [p[2] for p in out["parts"]] == ["s1", "s2", "s3", "s4", "s5", "s-rest"]
    assert out["parts"][-1][:2] == ["7 other models", 28000]
