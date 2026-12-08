"""A delegate worker's approval policy: ACP tool kind ``fetch`` only, recorded.

Unit tests drive ``ApprovalBroker.allow_kinds`` and the launcher's keywords;
the end-to-end tests run ``run_acp_task`` against ``garuda.acp.fake_agent``
asking for one permission of a given kind (no model).
"""

import asyncio
import os
import uuid

import pytest

from garuda.acp.broker import ApprovalBroker, Decision
from garuda.core.approval_outcome import approval_summary
from garuda.core.permissions import PermissionEngine
from garuda.core.sessions import SessionStore


def _call(kind):
    return {"toolCallId": "c1", "title": "WebFetch https://example.org", "kind": kind}


def _approvals(session_id):
    meta = SessionStore().load_meta(session_id)
    return meta, [v for k, v in meta.items() if k.startswith("approval:")]


def test_the_kind_policy_allows_only_its_kinds_and_records_each_decision():
    store = SessionStore()
    store.begin("s1", task="t", model="m", agent="a", workspace=".")
    decide = ApprovalBroker(PermissionEngine(), store=store).allow_kinds(
        ("fetch",), session_id="s1", runtime_id="claude")
    allowed = decide("WebFetch [acp]", _call("fetch"))
    assert allowed and allowed.tool_kind == "fetch" and allowed.reason == "kind-policy"
    for kind in ("execute", "edit", "delete", "move", "read", "search", "other", "switch_mode",
                 None, "FETCH"):
        assert decide("x", _call(kind)) is None
    _meta, (record,) = _approvals("s1")
    assert record["outcome"] == "allow" and record["via"] == "kind_policy"
    assert record["decided_by"] == "delegate_policy" and record["tool_kind"] == "fetch"
    assert record["pattern"] is None and record["command"] is None


def test_the_kind_policy_allows_nothing_it_cannot_record_or_after_cancellation():
    class Store:
        def update_meta(self, *_a, **_k):
            raise OSError("disk full")

    unrecorded = ApprovalBroker(PermissionEngine(), store=Store()).allow_kinds(
        ("fetch",), session_id="s", runtime_id="claude")
    assert unrecorded("x", _call("fetch")) is None
    unbound = ApprovalBroker(PermissionEngine(), store=None).allow_kinds(
        ("fetch",), session_id="s", runtime_id="claude")
    assert unbound("x", _call("fetch")) is None
    broker = ApprovalBroker(PermissionEngine(), store=SessionStore())
    broker._cancelled_reason = "turn cancelled"
    assert broker.allow_kinds(("fetch",), session_id="s", runtime_id="claude")(
        "x", _call("fetch")) is None


def test_a_decision_reports_the_allow_list_by_default():
    decision = Decision(True, "apr-1")
    assert (decision.tool_kind, decision.reason) == ("execute", "allow-list")


def _plan(runtime_id="claude", **fields):
    from garuda.runtime.roles import RolePlan

    return RolePlan(role="researcher", runtime_id=runtime_id, kind="acp", permissions="smart",
                    **fields)


@pytest.mark.parametrize("approve, mode, passed", [
    ((), None, False), (("fetch",), "default", True), ((), "default", False)])
async def test_the_launcher_passes_the_kinds_and_mode_only_for_a_delegate_session(
        monkeypatch, tmp_path, approve, mode, passed):
    from garuda.flows.engine import StepLaunch
    from garuda.flows.launch import launch_step
    from garuda.interfaces import runtime_cli

    seen = {}

    async def fake_run(task, **kwargs):
        seen.update(kwargs)
        return {"session_id": kwargs["session_id"], "status": "completed", "reply": "ok"}

    monkeypatch.setattr(runtime_cli, "run_acp_task", fake_run)
    plan = _plan(harness_mode="acceptEdits")
    await launch_step(StepLaunch(flow_session="f", step_id="research:r1-a", role="researcher",
                                 role_plan=plan, prompt="p", workspace=str(tmp_path),
                                 capability=None, attempt=1, no_edits=False,
                                 store=SessionStore(), approve_kinds=approve,
                                 harness_mode=mode))
    assert ("approvals_allow_kinds" in seen) is passed
    if passed:
        assert seen["approvals_allow_kinds"] == ("fetch",)
    assert seen["role_plan"].harness_mode == (mode or "acceptEdits")
    assert seen["no_edits"] is False


def test_the_forced_mode_is_within_a_smart_role_and_needs_no_more_than_readonly():
    from dataclasses import replace

    from garuda.flows import delegate
    from garuda.runtime.roles import acp_options, harness_mode, required_authority

    assert delegate.FORCED_MODES == {"claude": "default"}  # Codex is refused (#1002)
    forced = replace(_plan(), harness_mode=delegate.FORCED_MODES["claude"])
    assert harness_mode(forced) == "default"
    assert required_authority(forced) == "readonly"
    assert acp_options(forced, "0.110.1")["mode"] == "default"


# --- end to end against the fake agent ------------------------------------------------------


def _install(tmp_path, monkeypatch, kind):
    from tests.test_runtime_cli import _install_shim, _on_path, _trusted_settings

    _on_path(monkeypatch, tmp_path / "bin")
    _install_shim(tmp_path / "bin", profile="success", approval_kind=kind)
    _trusted_settings(tmp_path, monkeypatch)


async def _run(tmp_path, **kwargs):
    """The session id and the run's status (``None`` when the turn raised)."""
    from garuda.acp.protocol import AcpError
    from garuda.interfaces.runtime_cli import run_acp_task

    work = tmp_path / "scratch"
    work.mkdir()
    session_id = str(uuid.uuid4())
    try:
        summary = await asyncio.wait_for(run_acp_task(
            "research it", runtime_id="fakeacp", workspace=str(work), emit=lambda *_a: None,
            session_id=session_id, **kwargs), 90)
    except AcpError:
        return session_id, None
    return session_id, summary["status"]


async def test_a_fetch_ask_is_approved_and_recorded_with_the_kind_policy(tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, "fetch")
    session_id, status = await _run(tmp_path, approvals_allow_kinds=("fetch",))
    assert status == "completed"
    meta, (record,) = _approvals(session_id)
    assert record["outcome"] == "allow" and record["decided_by"] == "delegate_policy"
    assert record["via"] == "kind_policy" and record["tool_kind"] == "fetch"
    assert approval_summary(meta)["allowed"] == 1


@pytest.mark.parametrize("kind, kinds", [
    ("fetch", ()),             # every other caller: no policy, denied as before
    ("execute", ("fetch",)),   # only the listed kinds
    ("edit", ("fetch",)),
    ("read", ("fetch",)),
])
async def test_anything_else_is_denied_as_before(tmp_path, monkeypatch, kind, kinds):
    _install(tmp_path, monkeypatch, kind)
    session_id, status = await _run(tmp_path,
                                    **({"approvals_allow_kinds": kinds} if kinds else {}))
    assert status != "completed"
    meta, (record,) = _approvals(session_id)
    assert record["outcome"] == "deny" and "decided_by" not in record
    assert approval_summary(meta)["denied"] == 1


# --- the fetch policy (#1002) ---------------------------------------------------------------


def _fetch(url):
    return {"toolCallId": "c", "title": "WebFetch", "kind": "fetch",
            "rawInput": {"url": url, "prompt": "summarize"}}


@pytest.mark.parametrize("url", [
    "https://example.org/page", "http://example.com", "https://eur-lex.europa.eu/x?y=1#z",
    "https://8.8.8.8/dns", "https://[2606:4700:4700::1111]/", "HTTPS://Example.ORG:8443/a",
    "https://example.org./trailing-dot",
])
def test_a_public_http_url_is_approved(url):
    from garuda.acp.fetch_policy import public_fetch

    assert public_fetch(_fetch(url)) == (True, "a public http(s) URL")


@pytest.mark.parametrize("url", [
    "http://localhost:8080/", "http://LOCALHOST./", "http://intranet/", "http://printer.local/",
    "http://x.localhost/", "http://db.internal/", "http://nas.lan/", "http://r.home.arpa/",
    "http://127.0.0.1/", "http://10.1.2.3/", "http://172.16.0.1/", "http://192.168.1.1/",
    "http://169.254.169.254/latest/meta-data/", "http://0.0.0.0/", "http://100.64.0.1/",
    "http://224.0.0.1/", "http://255.255.255.255/", "http://[::1]/", "http://[fe80::1]/",
    "http://[fc00::1]/", "http://[::ffff:127.0.0.1]/", "http://[::ffff:7f00:1]/", "http://[::]/",
    "http://[2002:7f00:1::]/", "http://2130706433/", "http://0x7f000001/", "http://0x7f.1/",
    "http://0177.0.0.1/", "http://127.1/", "http://017700000001/", "http://1.2.3.4.5/",
    "http://example.123/", "http://user:pw@example.org/", "http://user@example.org/",
    "file:///etc/passwd", "ftp://example.org/", "gopher://example.org/", "https://",
    "http://exa mple.org/", "http://example.org\\@evil/", "http://example.org:99999/",
    "http://[::1/", "", 7, None,
])
def test_a_local_private_or_unreadable_url_is_refused(url):
    from garuda.acp.fetch_policy import public_fetch

    allowed, why = public_fetch(_fetch(url))
    assert allowed is False and why.startswith("fetch refused: ")


def test_a_search_without_a_url_is_approved_and_the_kind_policy_records_refusals():
    from garuda.acp.fetch_policy import public_fetch

    assert public_fetch({"kind": "fetch", "rawInput": {"query": "EU AI act"}})[0] is True
    assert public_fetch({"kind": "fetch"})[0] is True
    store = SessionStore()
    store.begin("s2", task="t", model="m", agent="a", workspace=".")
    decide = ApprovalBroker(PermissionEngine(), store=store).allow_kinds(
        ("fetch",), session_id="s2", runtime_id="claude", check=public_fetch)
    refused = decide("WebFetch [acp]", _fetch("http://169.254.169.254/"))
    assert not refused and refused.final is True and refused.reason == "kind-policy-denied"
    assert decide("WebFetch [acp]", _fetch("https://example.org/"))
    _meta, records = _approvals("s2")
    by_outcome = {r["outcome"]: r for r in records}
    assert by_outcome["deny"]["decided_by"] == "delegate_policy"
    assert "non-public IP address" in by_outcome["deny"]["reason"]
    assert by_outcome["allow"]["tool_kind"] == "fetch"
    # Every other caller: no predicate, every listed kind as before.
    plain = ApprovalBroker(PermissionEngine(), store=store).allow_kinds(
        ("fetch",), session_id="s2", runtime_id="claude")
    assert plain("x", _fetch("http://127.0.0.1/"))


# --- a delegate session end to end against the fake agent as Claude ---------------------------


@pytest.fixture
def claude_fake(tmp_path, monkeypatch):
    """The fake agent answering as claude-agent-acp 0.110.1 (proven mode option), offering
    Claude Code's `default` mode; its request comes from an arguments file per launch."""
    import shlex
    import stat
    import sys

    from tests.test_runtime_cli import REPO

    args = tmp_path / "fake-args"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "claude-fake"
    shim.write_text(f"#!/bin/sh\nPYTHONPATH={shlex.quote(str(REPO))} exec "
                    f"{shlex.quote(sys.executable)} -m garuda.acp.fake_agent "
                    "--profile config-options --extra-modes default,acceptEdits "
                    "--initial-mode acceptEdits "
                    "--agent-info '{\"version\": \"0.110.1\"}' "
                    f"$(cat {shlex.quote(str(args))}) \"$@\"\n")
    shim.chmod(shim.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    settings = tmp_path / "settings.yaml"
    settings.write_text("runtimes:\n  - {runtime_id: claude, kind: acp, command: [claude-fake], "
                        "version: '0.110.1', setup: shim}\n")
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    return args


async def _delegate_session(tmp_path, label, *, approve):
    from garuda.flows.engine import StepLaunch
    from garuda.flows.launch import launch_step

    scratch = tmp_path / label
    scratch.mkdir(mode=0o700)
    plan = _plan(harness_mode="acceptEdits", approvals_allow=("python -m pytest*",))
    from dataclasses import replace

    plan = replace(plan, approvals_allow=())
    outcome = await asyncio.wait_for(launch_step(StepLaunch(
        flow_session="f", step_id=f"research:{label}", role="researcher", role_plan=plan,
        prompt="research it", workspace=str(scratch), capability=None, attempt=1,
        no_edits=False, store=SessionStore(), approve_kinds=approve,
        harness_mode="default")), 90)
    meta, records = _approvals(outcome.session_id)
    return outcome, meta, records, scratch


@pytest.mark.parametrize("label, request_args, approve, outcome", [
    ("r1-fetch", "--approval-kind fetch --approval-url https://example.org/a", ("fetch",),
     "allow"),
    ("r1-search", "--approval-kind fetch", ("fetch",), "allow"),
    ("r1-private", "--approval-kind fetch --approval-url http://10.0.0.1/", ("fetch",), "deny"),
    ("r1-edit", "--approval-kind edit", ("fetch",), "deny"),
    ("lead-1", "--approval-kind fetch --approval-url https://example.org/a", (), "deny"),
    # The citation pass launches like a lead session: nothing is approved, not even a fetch.
    ("citer", "--approval-kind fetch --approval-url https://example.org/a", (), "deny"),
    ("citer-repair", "--approval-kind fetch", (), "deny"),
])
async def test_a_delegate_session_runs_in_ask_mode_and_gets_only_public_fetches(
        tmp_path, claude_fake, label, request_args, approve, outcome):
    claude_fake.write_text(request_args)
    result, meta, (record,), scratch = await _delegate_session(tmp_path, label, approve=approve)
    assert meta["acp_mode"]["mode"] == "default" and meta["acp_mode"]["source"] == "garuda"
    assert meta["role"]["harness_mode"] == "default" and "approvals_allow" not in meta["role"]
    assert record["outcome"] == outcome
    if outcome == "allow":
        assert result.success and record["decided_by"] == "delegate_policy"
    else:
        assert not result.success
    if label == "r1-private":
        assert record["decided_by"] == "delegate_policy" and "non-public" in record["reason"]
    assert os.listdir(scratch) == []  # Garuda itself leaves the scratch directory empty


# --- URL candidates found anywhere in the request (key names are not relied on) -------------


@pytest.mark.parametrize("call, allowed, words", [
    ({"title": "Fetch https://example.com/page", "kind": "fetch"}, True, "public"),
    ({"title": "Fetch http://192.168.0.10/admin", "kind": "fetch"}, False, "non-public"),
    ({"title": "WebFetch", "kind": "fetch",
      "rawInput": {"target": {"links": ["see http://127.0.0.1:8080/x"]}}}, False, "non-public"),
    ({"title": "WebFetch", "kind": "fetch",
      "rawInput": {"target": {"links": ["https://example.org/a"]}}}, True, "public"),
    ({"title": "Fetch https://example.com", "kind": "fetch",
      "rawInput": {"pages": ["https://example.org", "http://10.0.0.5/"]}}, False, "non-public"),
    ({"title": "WebFetch", "kind": "fetch", "rawInput": {"path": "file:///etc/passwd"}},
     False, "only http and https"),
    ({"title": "WebFetch", "kind": "fetch", "rawInput": {"src": "ftp://example.org/f"}},
     False, "only http and https"),
    ({"title": "WebFetch", "kind": "fetch", "rawInput": {"url": "example.org/no-scheme"}},
     False, "only http and https"),
    ({"title": 'Search "EU AI act timeline 2026"', "kind": "fetch",
      "rawInput": {"query": "EU AI act timeline 2026"}}, True, "web search"),
    ({"title": 'Search "status of http://localhost:3000/health"', "kind": "fetch",
      "rawInput": {"query": "status of http://localhost:3000/health"}}, False, "local"),
])
def test_every_url_the_request_names_is_checked(call, allowed, words):
    from garuda.acp.fetch_policy import public_fetch

    result, why = public_fetch(call)
    assert result is allowed and words in why


def test_a_request_too_large_or_deep_to_search_is_refused():
    from garuda.acp.fetch_policy import MAX_DEPTH, MAX_TEXT_CHARS, public_fetch

    deep: dict = {}
    cursor = deep
    for _ in range(MAX_DEPTH + 2):
        cursor["k"] = {}
        cursor = cursor["k"]
    for raw in (deep, {"q": "x" * (MAX_TEXT_CHARS + 1)}, {"q": ["a"] * 10_000}):
        allowed, why = public_fetch({"title": "t", "kind": "fetch", "rawInput": raw})
        assert allowed is False and "too large or too deep" in why


@pytest.mark.parametrize("url", [
    "http://１２７.０.０.１/", "http://127.0.0。1/", "http://169.254.169。254/latest/meta-data/",
    "http://10.0.0.1．/", "http://127.0.0.1。/", "http://metadata.google.internal。/",
    "http://foo.localhost。/", "http://a.localhost｡/", "http://ⓛⓞⓒⓐⓛⓗⓞⓢⓣ.ⓘⓝⓣⓔⓡⓝⓐⓛ/",
    "http://bücher.de/", "http://127.0.0.1　/",
])
def test_a_host_that_is_not_plain_ascii_is_refused(url):
    """A harness maps these (IDNA/UTS46) to loopback, private or metadata hosts."""
    from garuda.acp.fetch_policy import url_refusal

    assert url_refusal(url) is not None


def test_an_internationalized_name_is_fetched_by_its_ascii_form_and_localdomain_is_private():
    from garuda.acp.fetch_policy import url_refusal

    assert url_refusal("http://xn--bcher-kva.de/") is None
    assert "not plain ASCII" in url_refusal("http://bücher.de/")
    assert url_refusal("http://printer.localdomain/") == "a private host name"


@pytest.mark.parametrize("text", [
    "_http://127.0.0.1/", "1http://127.0.0.1/", "see http:\\\\127.0.0.1\\x", "http:/127.0.0.1/",
])
def test_free_text_url_forms_are_checked_not_passed_as_a_search(text):
    from garuda.acp.fetch_policy import public_fetch

    allowed, why = public_fetch({"title": "Search", "kind": "fetch", "rawInput": {"q": text}})
    assert allowed is False, why
