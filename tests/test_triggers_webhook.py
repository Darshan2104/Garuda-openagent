"""Webhook triggers: who may start a flow, and that one event starts one (#1281).

Most tests talk to the real listener over a socket. Flow processes are played by
``Host`` from the dispatch tests, except in the last ones, where the listener and a
check-only flow are real processes. No model runs.
"""

import asyncio
import contextlib
import hashlib
import hmac
import http.client
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

from garuda.config import garuda_yaml as gy
from garuda.config.agent_home import global_settings_path
from garuda.context import redact
from garuda.interfaces.main import build_parser
from garuda.interfaces.triggers_cli import run_triggers
from garuda.runtime import strict_store as ss
from garuda.triggers import dispatch, listener, settings, view, webhooks
from garuda.triggers.sources import webhook as source
from garuda.triggers.store import TriggerStore
from tests.planted_bugs import Fault, assert_catches
from tests.test_triggers_dispatch import START, Crash, Host

BODY = b'{"status": "failed", "run": 7}'


def triggers(on=None, name="audit", **options) -> dict:
    return settings.parse({name: {"on": {"webhook": on or {}}, "flow": "review", "task": "Look.",
                                  "workspace": "/tmp", **options}})


class Hooks:
    """A computer with one webhook trigger, its secret, and a receiver."""

    def __init__(self, root: Path, mp, on=None, **options):
        self.root, self.mp, self.elapsed = root, mp, 0.0
        self.host = Host(root, mp, *triggers(on, **options).values())
        mp.setattr(settings, "load", lambda: self.host.triggers)
        self.secret = webhooks.make_secret(root, "audit")
        self.lines: list[str] = []
        self.restart()

    def restart(self, *, start=None):
        """A new listener process: only what is on disk is left."""
        self.receiver = webhooks.Receiver(
            self.root, clock=lambda: self.host.now, elapsed=lambda: self.elapsed,
            start=start or self._start, say=self.lines.append)

    def _start(self, *args):
        with contextlib.suppress(Crash):  # the program stopped in this thread
            return dispatch.start_next(*args, spawn=self.host.spawn, watch=1)

    def send(self, body=BODY, name="audit", secret=None, **headers) -> webhooks.Answer:
        """A bearer request, straight to the receiver."""
        given = {"authorization": f"Bearer {secret or self.secret}",
                 "content-type": "application/json",
                 **{k.replace("_", "-"): v for k, v in headers.items()}}
        answer = self.receiver.receive(name, given, body)
        self.receiver.close()
        return answer


@pytest.fixture
def hooks(tmp_path, monkeypatch):
    return lambda *args, **options: Hooks(tmp_path / "root", monkeypatch, *args, **options)


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@contextlib.contextmanager
def listening(receiver):
    """The real listener on a free port, in a thread of its own."""
    ready, box = threading.Event(), {}

    async def main():
        box["listener"] = found = listener.Listener(receiver)
        server = await found.start("127.0.0.1", 0)
        box.update(port=server.sockets[0].getsockname()[1], stop=asyncio.Event(),
                   loop=asyncio.get_running_loop())
        ready.set()
        await box["stop"].wait()
        server.close()

    thread = threading.Thread(target=lambda: asyncio.run(main()))
    thread.start()
    assert ready.wait(10)
    try:
        yield box
    finally:
        box["loop"].call_soon_threadsafe(box["stop"].set)
        thread.join(20)
        assert not thread.is_alive()


def post(port, body=BODY, path="/hooks/audit", method="POST", **headers) -> tuple[int, dict]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    given = {"Content-Type": "application/json",
             **{k.replace("_", "-"): v for k, v in headers.items()}}
    connection.request(method, path, body, given)
    answer = connection.getresponse()
    return answer.status, json.loads(answer.read())


def raw(port, data: bytes, *, hang_up=False) -> bytes:
    """What the listener answers to exactly these bytes."""
    with socket.create_connection(("127.0.0.1", port), timeout=20) as s:
        with contextlib.suppress(OSError):  # it may answer and close while we send
            s.sendall(data)
            if hang_up:
                s.shutdown(socket.SHUT_WR)
        got = b""
        with contextlib.suppress(ConnectionResetError):
            while chunk := s.recv(65536):
                got += chunk
        return got


def head(*lines: str, length: int | str = len(BODY)) -> bytes:
    given = [*lines, f"Content-Length: {length}"] if length != "" else list(lines)
    return "\r\n".join(["POST /hooks/audit HTTP/1.1", "Host: x", "Content-Type: application/json",
                        *given, "", ""]).encode()


# -- settings ------------------------------------------------------------------------------


def test_the_settings_say_what_to_match():
    (trigger,) = triggers({"when": {"status": "failed", "n": 1, "on_main": True, "x": None}}).values()
    said = trigger.source.describe(trigger.spec)
    assert said == 'webhook when status = "failed", n = 1, on_main = true, x = null'
    (trigger,) = triggers({}).values()
    assert trigger.source.describe(trigger.spec) == "webhook"


@pytest.mark.parametrize("on,said", [
    (None, "must be a mapping"), ("s3cr3t-value", "must be a mapping"),
    ({"secret": "s3cr3t-value"}, "A secret never goes in this file"),
    ({"when": {}}, "1 to 20"), ({"when": ["a"]}, "1 to 20"), ({"when": None}, "1 to 20"),
    ({"when": {True: 1}}, "must be text"), ({"when": {"a": {"b": 1}}}, "must be text, a number"),
    ({"when": {"a": float("nan")}}, "must be text, a number"),
    ({"when": {"token": "s3cr3t-value"}}, "looks like a secret"),
    ({"when": {"a": "ghp_" + "s3cr3t" * 5}}, "looks like a secret"),
])
def test_unclear_settings_and_secrets_in_them_are_refused(on, said):
    with pytest.raises(settings.TriggerSettingsError, match=said) as refused:
        settings.parse({"audit": {"on": {"webhook": on}, "flow": "f", "task": "t",
                                  "workspace": "/tmp"}})
    assert "s3cr3t" not in str(refused.value)


@pytest.mark.parametrize("when,body,matches", [
    ({"status": "failed"}, {"status": "failed", "more": 1}, True),
    ({"status": "failed"}, {"status": "Failed"}, False),
    ({"status": "failed"}, {"run": {"status": "failed"}}, False),
    ({"status": "failed"}, ["status", "failed"], False),
    ({"n": 1}, {"n": "1"}, False), ({"n": 1}, {"n": True}, False), ({"n": 1}, {"n": 1.0}, False),
    ({"n": 1}, {"n": 1}, True), ({"ok": False}, {"ok": 0}, False), ({"ok": False}, {"ok": False}, True),
    ({"x": None}, {}, False), ({"x": None}, {"x": None}, True),
    ({"a": 1, "b": 2}, {"a": 1}, False),
])
def test_when_compares_top_level_fields_and_their_types(hooks, when, body, matches):
    here = hooks({"when": when})
    answer = here.send(json.dumps(body).encode())
    assert answer.status == (202 if matches else 200)
    assert len(here.host.ran) == matches
    if not matches:
        assert answer.body["status"] == "ignored" and here.host.rows() == []


# -- proof of the sender -------------------------------------------------------------------


def test_a_bearer_token_or_a_signature_starts_a_flow(hooks):
    here = hooks()
    with listening(here.receiver) as at:
        first = post(at["port"], Authorization=f"Bearer {here.secret}", Idempotency_Key="1")
        here.receiver.close()  # the first run has ended, so the second is no overlap
        second = post(at["port"], X_Hub_Signature_256=sign(here.secret, BODY), X_GitHub_Delivery="2")
    here.receiver.close()
    assert (first[0], second[0]) == (202, 202) and first[1]["event"] == here.host.rows()[0]["id"]
    assert sorted(here.host.ran) == ["github:2", "id:1"]


@pytest.mark.parametrize("wrong", ["secret", "body", "sha1", "one-of-two", "basic", "none", "empty"])
def test_a_request_without_proof_is_refused_and_changes_nothing(hooks, wrong):
    here = hooks()
    right = sign(here.secret, BODY)
    headers, body = {
        "secret": ({"X_Hub_Signature_256": sign("x" * 43, BODY)}, BODY),
        "body": ({"X_Hub_Signature_256": right}, BODY.replace(b"7", b"8")),
        "sha1": ({"X_Hub_Signature": "sha1=" + hmac.new(here.secret.encode(), BODY, "sha1").hexdigest()},
                 BODY),
        "one-of-two": ({"X_Hub_Signature_256": right, "Authorization": "Bearer no"}, BODY),
        "basic": ({"Authorization": f"Basic {here.secret}"}, BODY),
        "none": ({}, BODY),
        "empty": ({"Authorization": "Bearer ", "X_Hub_Signature_256": ""}, BODY),
    }[wrong]
    with listening(here.receiver) as at:
        assert post(at["port"], body, **headers) == (401, webhooks.UNAUTHORIZED.body)
    assert here.host.ran == [] and not (here.root / "triggers").exists()


def names_stay_unknown(root: Path) -> None:
    """A stranger gets the same answers for a trigger, a paused one and no trigger, after
    the same work, and the body is not parsed nor any trigger's record or settings read."""
    with pytest.MonkeyPatch.context() as mp:
        here = Hooks(root, mp)
        with here.host.store.edit("audit") as document:
            dispatch.pause(document, START, by="user", reason="paused by you")
        here.restart()
        work = []

        def touched(what):
            return lambda *a, **k: work.append(what) or pytest.fail(f"a stranger's request: {what}")

        real = webhooks._equal
        mp.setattr(webhooks, "_equal", lambda a, b: work.append(("compare", len(b))) or real(a, b))
        mp.setattr(settings, "load", touched("settings"))
        mp.setattr(TriggerStore, "read", touched("record"))

        def ask(name, state):
            work.clear()
            answers = []
            for headers in ({"authorization": "Bearer guess"},
                            {"x-hub-signature-256": sign("guess", b"{")}):
                answers.append(here.receiver.receive(name, headers, b"{"))
            return state, answers, list(work)

        seen = [ask("audit", "paused")[1:], ask("nothere", "unknown")[1:]]
        (here.root / "settings.json").unlink()
        seen += [ask("audit", "disabled")[1:], ask("../audit", "odd")[1:]]
        assert all(one == seen[0] for one in seen), "names can be told apart"
        assert seen[0][0] == [webhooks.UNAUTHORIZED] * 2 and len(seen[0][1]) == 2
        # The limit says nothing either: it is one count for every name.
        for turn in range(webhooks.REQUESTS_PER_MINUTE):
            here.receiver.receive(f"n{turn}", {"authorization": "Bearer guess"}, b"{")
        limited = [here.receiver.receive(name, {"authorization": "Bearer guess"}, b"{")
                   for name in ("audit", "nothere")]
        assert limited[0] == limited[1] and limited[0].status == 429, "names can be told apart"


def _unknown_name_leaves_early(mp) -> None:
    receive = webhooks.Receiver.receive

    def early(self, name, headers, body):
        if name not in webhooks.load_secrets(self.store.root):
            return self.unproved(webhooks.UNAUTHORIZED)
        return receive(self, name, headers, body)

    mp.setattr(webhooks.Receiver, "receive", early)


def test_a_stranger_cannot_learn_a_name(tmp_path):
    assert_catches(names_stay_unknown, Fault("an unknown name is refused before the proof",
                                             _unknown_name_leaves_early, "told apart"), tmp_path)


def test_the_proof_comes_before_the_parsing(hooks, monkeypatch):
    here = hooks()
    parsed = []
    real = webhooks._not_json
    monkeypatch.setattr(webhooks, "_not_json", lambda v: parsed.append(v) or real(v))
    assert here.send(b"NaN", secret="x" * 43).status == 401 and parsed == []
    assert here.send(b"NaN").status == 400 and parsed == ["NaN"]


def test_a_trigger_taken_out_of_the_settings_answers_like_an_unknown_one(hooks):
    here = hooks()
    here.host.triggers.clear()
    assert here.send() == webhooks.UNAUTHORIZED


# -- once ----------------------------------------------------------------------------------


def two_copies_at_once(root: Path) -> None:
    """The same delivery on many connections at the same moment starts one flow."""
    with pytest.MonkeyPatch.context() as mp:
        here = Hooks(root, mp, overlap="queue_one")
        got, together = [], threading.Barrier(8)
        with listening(here.receiver) as at:
            def one():
                together.wait()
                got.append(post(at["port"], X_Hub_Signature_256=sign(here.secret, BODY),
                                X_GitHub_Delivery="5e3c9a10-aaaa"))

            threads = [threading.Thread(target=one) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        here.receiver.close()
        for _ in range(3):
            here.host.tick()
        assert len(here.host.ran) == 1, f"started {len(here.host.ran)} flows"
        assert sorted(status for status, _ in got) == [200] * 7 + [202]
        assert len({body["event"] for _, body in got}) == 1


def same_body_in_the_window(root: Path) -> None:
    """A body without an id is a repeat for ten minutes, wherever a clock's window ends,
    after a restart, and when many copies come at the same moment."""
    with pytest.MonkeyPatch.context() as mp:
        here = Hooks(root, mp)
        here.host.now = START - START % 600 + 599  # one second before a round ten minutes
        first = here.send()
        here.host.now += 2
        copies = []
        threads = [threading.Thread(target=lambda: copies.append(here.send())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        here.restart()
        here.host.now += 597
        copies.append(here.send())
        assert len(here.host.ran) == 1, f"started {len(here.host.ran)} flows"
        assert {(c.status, c.body["event"]) for c in copies} == {(200, first.body["event"])}
        here.host.now += 1  # ten minutes after the first
        assert here.send().status == 202 and len(here.host.ran) == 2
        assert here.send(BODY + b" ").status == 202  # another body


def _fixed_window(mp) -> None:
    mp.setattr(webhooks.Receiver, "_first_seen", lambda self, name, digest, now: int(now // 600))


@pytest.mark.parametrize("scenario,fault", [
    (two_copies_at_once, Fault("the event's id does not come from the delivery id", lambda mp:
                               mp.setattr(dispatch, "event_id", lambda *_: uuid.uuid4().hex[:16]),
                               "started [2-9] flows")),
    (same_body_in_the_window, Fault("windows of ten minutes by the clock", _fixed_window,
                                    "started 2 flows")),
], ids=["copies", "window"])
def test_a_repeat_starts_no_second_flow(scenario, fault, tmp_path):
    assert_catches(scenario, fault, tmp_path)


def test_a_repeat_is_answered_with_the_first_id_across_a_restart(hooks):
    here = hooks()
    first = here.send(x_github_delivery="abc")
    here.restart()
    again = here.send(b'{"other": "body"}', x_github_delivery="abc")
    assert (first.status, again.status) == (202, 200)
    assert first.body["event"] == again.body["event"] and len(here.host.ran) == 1
    # Another kind of id is another event, and so is the same id at another trigger.
    assert here.send(idempotency_key="abc").status == 202
    here.host.triggers.update(triggers(name="other"))
    other = webhooks.make_secret(here.root, "other")
    assert here.send(name="other", secret=other, x_github_delivery="abc").status == 202
    assert here.send(name="other", x_github_delivery="abc") == webhooks.UNAUTHORIZED


@pytest.mark.parametrize("delivery", ["", "a b", "x" * 201, "é", "\x1b[31m"])
def test_an_odd_delivery_id_is_refused(hooks, delivery):
    here = hooks()
    assert here.send(x_github_delivery=delivery).body["error"]["code"] == "webhook.bad_delivery_id"
    assert here.host.ran == []


def test_an_event_left_by_a_crash_right_after_storing_starts_once(hooks):
    here = hooks()
    here.restart(start=lambda *a: None)  # the listener dies between storing and starting
    first = here.send(x_github_delivery="1")
    assert first.status == 202 and here.host.states() == ["queued"] and here.host.ran == []
    here.restart()
    here.host.tick()  # the timer starts it
    again = here.send(x_github_delivery="1")
    assert (again.status, again.body["event"]) == (200, first.body["event"])
    assert here.host.ran == ["github:1"]


@pytest.mark.parametrize("header", [{"x_github_delivery": "1"}, {}], ids=["id", "body"])
@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("at", range(1, 6))
def test_a_crash_at_any_write_loses_nothing_and_repeats_nothing(hooks, header, when, at):
    """The sender got no answer, so it sends the same thing again."""
    here = hooks()
    here.host.crash_at = (here.host.writes + at, when)
    with contextlib.suppress(Crash):
        here.send(**header)
    for row in here.host.rows():
        here.host._bury(row["id"])
    here.host.crash_at = None
    here.restart()
    here.host.now += 1
    answer = here.send(**header)
    assert answer.status in (200, 202)
    for _ in range(3):
        here.host.tick(dispatch.START_LIMIT_SEC + 1)
    assert len(here.host.rows()) == 1 and len(here.host.ran) <= 1
    if at == 1 or answer.status == 202:
        assert len(here.host.ran) == 1  # a crash before the claim lost nothing


# -- limits --------------------------------------------------------------------------------


def strangers_do_not_use_the_allowance(root: Path) -> None:
    """However many wrong requests come for a trigger, its real sender is still heard."""
    with pytest.MonkeyPatch.context() as mp:
        here = Hooks(root, mp)
        answers = [here.send(secret="x" * 43).status for _ in range(200)]
        assert answers == [401] * 60 + [429] * 140
        assert here.send(x_github_delivery="real").status == 202, "the real sender was refused"
        assert sum("without proof" in line for line in here.lines) == 1


def _one_count_for_all(mp) -> None:
    real = webhooks.Receiver.unproved

    def unproved(self, answer):
        self._allowances["audit"] = self._strangers
        return real(self, answer)

    mp.setattr(webhooks.Receiver, "unproved", unproved)


def test_strangers_do_not_use_up_the_senders_allowance(tmp_path):
    assert_catches(strangers_do_not_use_the_allowance, Fault(
        "one count for the sender and for strangers", _one_count_for_all, "real sender was refused"),
        tmp_path)


def test_a_sender_gets_sixty_requests_a_minute_and_refused_ones_count(hooks):
    here = hooks({"when": {"status": "failed"}})
    for turn in range(webhooks.REQUESTS_PER_MINUTE):
        body, status = [(b"{", 400), (b"{}", 200), (BODY, 200 if turn > 2 else 202)][turn % 3]
        assert here.send(body).status == status
    here.elapsed = 59.0
    answer = here.send(x_github_delivery="new")
    assert answer.status == 429 and 1 <= int(answer.headers["Retry-After"]) <= 2
    here.elapsed = 60.0
    assert here.send(x_github_delivery="new").status == 202  # nothing of the refused one was kept


def test_the_daily_limit_counts_webhooks(hooks):
    here = hooks(daily_limit=1)
    assert [here.send(x_github_delivery=str(n)).status for n in range(2)] == [202, 202]
    assert [(r["state"], r["code"]) for r in here.host.rows()] == [
        ("completed", None), ("skipped", "daily_limit")]


def test_what_a_proved_sender_is_told_when_nothing_can_start(hooks, monkeypatch):
    here = hooks()
    with here.host.store.edit("audit") as document:
        dispatch.pause(document, START, by="user", reason="paused by you")
    assert here.send(x_github_delivery="1").body["status"] == "skipped"
    (here.root / "settings.json").unlink()
    off = here.send(x_github_delivery="2")
    assert (off.status, off.body["error"]["code"]) == (503, "triggers.disabled")

    def broken():
        raise settings.TriggerSettingsError("audit: bad")

    monkeypatch.setattr(settings, "load", broken)
    assert here.send(x_github_delivery="3").body["error"]["code"] == "settings.invalid"
    assert len(here.host.rows()) == 1 and here.host.ran == []


def test_an_event_that_cannot_be_stored_is_not_acknowledged(hooks):
    here = hooks()
    here.host.store.directory("audit").mkdir(parents=True)
    (here.host.store.directory("audit") / "state.json").write_text("{")
    answer = here.send()
    assert (answer.status, answer.body["error"]["code"]) == (503, "triggers.record_unusable")
    (here.root / "webhook" / "secrets.json").chmod(0o644)  # others may have read it
    assert here.send().body["error"]["code"] == "webhook.unavailable"


def test_a_github_ping_starts_nothing(hooks):
    here = hooks()
    assert here.send(b'{"zen": "x"}', x_github_event="ping", x_github_delivery="1").status == 200
    assert here.host.rows() == []


def test_the_settings_are_read_for_every_request(hooks):
    here = hooks({"when": {"status": "failed"}})
    here.host.triggers.update(triggers({"when": {"status": "ok"}}))
    assert here.send().body["status"] == "ignored"


# -- the wire ------------------------------------------------------------------------------


def test_the_answer_does_not_wait_for_the_start(hooks):
    here = hooks()
    slow = threading.Event()
    here.restart(start=lambda *a: slow.wait(20))
    with listening(here.receiver) as at:
        began = time.monotonic()
        assert post(at["port"], Authorization=f"Bearer {here.secret}")[0] == 202
        assert time.monotonic() - began < 5
        slow.set()


def test_requests_that_are_refused_by_their_head(hooks):
    here = hooks()
    auth = f"Authorization: Bearer {here.secret}"
    signed = f"X-Hub-Signature-256: {sign(here.secret, BODY)}"
    cases = [
        (head(auth, "Origin: https://x.test") + BODY, 403),
        (head(auth, "Origin: null") + BODY, 403),
        (head(auth).replace(b"POST", b"GET") + BODY, 405),
        (head(auth).replace(b"/hooks/audit", b"/audit") + BODY, 404),
        (head(auth, length="") + BODY, 411),
        (head(auth, "Transfer-Encoding: chunked", length="") + b"0\r\n\r\n", 411),
        (head(auth, "Transfer-Encoding: chunked") + b"0\r\n\r\n", 411),
        (head(auth, length="-1") + BODY, 400), (head(auth, length="1e3") + BODY, 400),
        (head(auth, f"Content-Length: {len(BODY)}") + BODY, 400),
        (head(auth, "authorization: Bearer x") + BODY, 400),
        (head(signed, signed) + BODY, 400),
        (head(auth, "X-GitHub-Delivery: 1", "X-GitHub-Delivery: 2") + BODY, 400),
        (head(auth, " folded: x") + BODY, 400), (head(auth, "a : x") + BODY, 400),
        (head(auth, "a: x\nb: y") + BODY, 400),
        (b"hello\r\n\r\n", 400), (b"\x16\x03\x01\r\n\r\n", 400),
        (head(auth, "X: " + "x" * listener.MAX_HEAD) + BODY, 431),
        (head(auth, length=listener.MAX_BODY + 1) + b"x" * 200_000, 413),
        (head(auth, length="9" * 18), 413), (head(auth, length="9" * 19), 400),
        (head("Content-Type: text/plain", auth) + BODY, 400),
        (head(auth).replace(b"application/json", b"text/plain") + BODY, 415),
        (head(auth) + BODY[:-5], 400),  # shorter than it says, then hung up
    ]
    with listening(here.receiver) as at:
        for sent, status in cases:
            got = raw(at["port"], sent, hang_up=status == 400)
            assert got.startswith(b"HTTP/1.1 %d " % status), (sent[:300], got[:200])
            assert here.secret.encode() not in got
        assert raw(at["port"], b"", hang_up=True) == b""
        assert here.host.ran == []
        # A body longer than it says is cut there, so its signature is wrong.
        long = raw(at["port"], head(signed, length=len(BODY) - 1) + BODY)
        assert long.startswith(b"HTTP/1.1 401 ")


def test_a_body_of_exactly_the_limit_and_expect_continue_work(hooks):
    here = hooks()
    body = b'{"a":"' + b"x" * (listener.MAX_BODY - 8) + b'"}'
    assert len(body) == listener.MAX_BODY
    with listening(here.receiver) as at:
        assert post(at["port"], body, Authorization=f"Bearer {here.secret}")[0] == 202
        assert post(at["port"], body + b" ", Authorization=f"Bearer {here.secret}")[0] == 413
        with socket.create_connection(("127.0.0.1", at["port"]), timeout=20) as s:
            s.sendall(head(f"Authorization: Bearer {here.secret}", "Expect: 100-continue"))
            assert s.recv(100).startswith(b"HTTP/1.1 100 Continue\r\n\r\n")
            s.sendall(BODY)
            assert s.recv(1000).startswith(b"HTTP/1.1 202 ")
    here.receiver.close()
    data = TriggerStore(here.root).read("audit")["events"]
    assert len(data) == 2 and len(json.dumps(data)) < 40_000


def test_slow_requests_end_and_many_open_ones_do_not_keep_a_sender_out(hooks, monkeypatch):
    here = hooks()
    monkeypatch.setattr(listener, "HEAD_SEC", 1)
    monkeypatch.setattr(listener, "BODY_SEC", 1)
    auth = f"Authorization: Bearer {here.secret}"
    with listening(here.receiver) as at:
        for partial in (b"POST /hooks/audit HTTP/1.1\r\n", head(auth) + b"{"):
            with socket.create_connection(("127.0.0.1", at["port"]), timeout=20) as s:
                s.sendall(partial)
                began, got = time.monotonic(), b""
                s.settimeout(0.3)
                while time.monotonic() - began < 10:  # a byte now and then does not help
                    try:
                        s.sendall(b"x")
                        if not (chunk := s.recv(1000)):
                            break
                        got += chunk
                    except TimeoutError:
                        continue
                    except OSError:
                        break
                assert got.startswith(b"HTTP/1.1 408 ") and time.monotonic() - began < 6
        monkeypatch.setattr(listener, "HEAD_SEC", 60)
        idle = [socket.create_connection(("127.0.0.1", at["port"]), timeout=20)
                for _ in range(listener.MAX_READING + 40)]
        try:
            for s in idle:
                s.sendall(b"POST /hooks")
            assert post(at["port"], Authorization=f"Bearer {here.secret}")[0] == 202
            assert len(at["listener"]._reading) <= listener.MAX_READING
        finally:
            for s in idle:
                s.close()


def test_a_stuck_disk_does_not_hang_the_sender_or_other_requests(hooks, monkeypatch):
    here = hooks()
    stuck = threading.Event()
    monkeypatch.setattr(listener, "ANSWER_SEC", 0.5)
    monkeypatch.setattr(here.receiver, "_deliver", lambda *a: stuck.wait(20) and
                        webhooks.Answer(202, {}))
    with listening(here.receiver) as at:
        assert post(at["port"], Authorization=f"Bearer {here.secret}")[0] == 503
        assert post(at["port"], Authorization="Bearer x")[0] == 401
        stuck.set()


@pytest.mark.parametrize("host,ok", [
    ("127.0.0.1", True), ("::1", True), ("localhost", True), ("0.0.0.0", False), ("::", False),
    ("192.168.1.4", False), ("example.com", False), ("", False),
])
def test_only_a_local_address_is_listened_on(host, ok, capsys, monkeypatch):
    monkeypatch.setattr(listener.asyncio, "run", lambda coroutine: coroutine.close())
    assert cli("serve", "--host", host) == (0 if ok else 2)
    assert ("triggers.not_local" in capsys.readouterr().err) is not ok


# -- commands, and the whole way with real processes ---------------------------------------


def cli(*argv) -> int:
    return run_triggers(build_parser().parse_args(["triggers", *argv]))


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A user with one webhook trigger whose flow is one check step. Triggers are on, but
    no timer is installed."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir(mode=0o700)
    root, work = tmp_path / "root", tmp_path / "work"
    monkeypatch.setenv("GARUDA_TRIGGERS_ROOT", str(root))
    work.mkdir()
    (work / "step.sh").write_text("echo ran >> ran.txt\n")
    monkeypatch.chdir(tmp_path)
    global_settings_path().write_text(
        "flows: {branching: true, check_steps: true}\n"
        "triggers:\n  ci-failed:\n    on: {webhook: {when: {status: failed}}}\n    flow: probe\n"
        f"    task: Look at it.\n    workspace: {work}\n"
        "  nightly:\n    on: {schedule: {every: 6h}}\n    flow: probe\n    task: Look.\n"
        f"    workspace: {work}\n")
    gy.user_path().write_text("version: 1\nflows:\n  probe:\n    steps:\n"
                              "      - {id: look, check: {run: 'sh step.sh'}}\n")
    ss.write_document(root / "settings.json", {"version": 1, "enabled": True})
    return tmp_path


def secret_of(said: str) -> str:
    return re.search(r"^secret:  ([A-Za-z0-9_-]{43})$", said, re.M)[1]


def test_the_secret_is_shown_once_and_can_be_replaced(home, capsys):
    root = home / "root"
    assert cli("webhook", "ci-failed", "--port", "9000") == 0
    said = capsys.readouterr().out
    secret = secret_of(said)
    assert "address: http://127.0.0.1:9000/hooks/ci-failed\n" in said
    path = root / "webhook" / "secrets.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert cli("webhook", "ci-failed") == 0
    said = capsys.readouterr().out
    assert secret not in said and "not shown again" in said
    assert webhooks.load_secrets(root) == {"ci-failed": secret}
    assert cli("webhook", "ci-failed", "--new-secret") == 0
    new = secret_of(capsys.readouterr().out)
    assert new != secret and webhooks.load_secrets(root) == {"ci-failed": new}
    receiver = webhooks.Receiver(root, start=lambda *a: None, say=lambda line: None)
    given = {"content-type": "application/json"}
    assert [receiver.receive("ci-failed", {**given, "authorization": f"Bearer {s}"}, BODY).status
            for s in (secret, new)] == [401, 202]
    assert cli("webhook", "nightly") == 2 and "triggers.not_webhook" in capsys.readouterr().err
    assert cli("webhook", "nope") == 2 and "triggers.unknown" in capsys.readouterr().err
    path.write_text("{")
    assert cli("webhook", "ci-failed", "--new-secret") == 2  # it may hold other secrets


@contextlib.contextmanager
def served(home: Path):
    """``garuda triggers serve`` as its own process."""
    log = home / f"serve-{time.monotonic_ns()}.log"
    with open(log, "wb") as out:
        process = subprocess.Popen([sys.executable, "-P", "-m", "garuda.interfaces.main", "triggers",
                                    "serve", "--port", "0"], stdout=out, stderr=out, cwd=home)
    try:
        deadline = time.monotonic() + 60
        while not (found := re.findall(rb"127\.0\.0\.1:(\d+)/hooks", log.read_bytes())):
            assert process.poll() is None and time.monotonic() < deadline, log.read_text()
            time.sleep(0.05)
        yield process, int(found[-1])
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(30)


def no_secret_is_written(root: Path) -> None:
    """A delivery in GitHub's format, sent twice around a kill, starts one real flow; no file
    of it has the secret, though the body repeats it, plain and with an escape."""
    with pytest.MonkeyPatch.context() as mp:
        home = root
        for name, value in {"HOME": home / "home", "GARUDA_TRIGGERS_ROOT": home / "root",
                            "GARUDA_SESSIONS_DIR": home / "sessions",
                            "GARUDA_LEASES_DIR": home / "leases",
                            "GARUDA_GLOBAL_SETTINGS": home / "agent" / "settings.yaml"}.items():
            mp.setenv(name, str(value))
        work = home / "work"
        for folder in (home / "home", home / "agent", work):
            folder.mkdir(mode=0o700)
        (work / "step.sh").write_text("echo ran >> ran.txt\n")
        global_settings_path().write_text(
            "flows: {branching: true, check_steps: true}\n"
            "triggers:\n  ci-failed:\n    on: {webhook: {when: {status: failed}}}\n    flow: probe\n"
            f"    task: Look at it.\n    workspace: {work}\n")
        gy.user_path().write_text("version: 1\nflows:\n  probe:\n    steps:\n"
                                  "      - {id: look, check: {run: 'sh step.sh'}}\n")
        ss.write_document(home / "root" / "settings.json", {"version": 1, "enabled": True})
        secret = webhooks.make_secret(home / "root", "ci-failed")
        escaped = f"\\u{ord(secret[0]):04x}{secret[1:]}"
        body = f'{{"status": "failed", "echo": "{secret}", "again": "{escaped}"}}'.encode()
        headers = {"X_Hub_Signature_256": sign(secret, body), "X_GitHub_Event": "workflow_run",
                   "X_GitHub_Delivery": "0b989ba4-242f-11e5-81e1-c7b6966d2516",
                   "User_Agent": "GitHub-Hookshot/044aadd"}
        store, path = TriggerStore(home / "root"), "/hooks/ci-failed"
        with served(home) as (process, port):
            first = post(port, body, path, **headers)
            assert first[0] == 202, first
            assert post(port, body, path, Authorization=f"Bearer {secret}x")[0] == 401
            deadline = time.monotonic() + 60
            while store.read("ci-failed")["events"][0]["state"] in ("queued", "starting"):
                assert time.monotonic() < deadline
                time.sleep(0.05)
            process.send_signal(signal.SIGKILL)
        with served(home) as (process, port):
            assert post(port, body, path, **headers) == (200, {**first[1], "status": "repeat"})
            process.terminate()
            assert process.wait(30) == 0
        deadline = time.monotonic() + 60
        while (row := view.history(store, "ci-failed", time.time())[0])["state"] != "completed":
            assert time.monotonic() < deadline and row["state"] in ("starting", "running"), row
            time.sleep(0.1)
        assert (work / "ran.txt").read_text() == "ran\n"
        assert len(store.read("ci-failed")["events"]) == 1
        assert row["key"] == "github:0b989ba4-242f-11e5-81e1-c7b6966d2516"
        shown = subprocess.run([sys.executable, "-P", "-m", "garuda.interfaces.main", "triggers",
                                "list", "--json"], capture_output=True, cwd=home, check=False)
        assert row["id"].encode() in shown.stdout
        (home / "list.json").write_bytes(shown.stdout + shown.stderr)
        kept = home / "root" / "webhook" / "secrets.json"
        files = [p for p in home.rglob("*") if p.is_file() and p != kept]
        assert any(p.is_relative_to(home / "sessions") for p in files) and len(files) > 8
        found = [str(p.relative_to(home)) for p in files if secret[1:].encode() in p.read_bytes()]
        assert found == [], f"the secret is in {found}"


def test_a_real_delivery_sent_twice_starts_one_flow_and_writes_no_secret(tmp_path):
    # The listener is another process, so the bug is planted through its start-up file.
    def plant(mp):
        site = tmp_path / "site"
        site.mkdir()
        (site / "sitecustomize.py").write_text(
            "import garuda.context.redact as r\nr.register_secret = lambda value: None\n")
        mp.setenv("PYTHONPATH", os.pathsep.join([str(site), str(Path(redact.__file__).parents[2])]))

    assert_catches(no_secret_is_written, Fault("the secret is not known to the redaction", plant,
                                               "the secret is in"), tmp_path / "run")


def test_the_defaults_agree():
    args = build_parser().parse_args(["triggers", "serve"])
    assert (args.host, args.port) == ("127.0.0.1", source.DEFAULT_PORT)
