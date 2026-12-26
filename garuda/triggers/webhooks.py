"""What one webhook request means: who sent it, and whether it is a new event.

:class:`Receiver` knows no sockets; :mod:`garuda.triggers.listener` reads the
requests. The order is the point:

1. *Proof.* Every request without the trigger's secret gets the same answer after
   the same work, whether or not the name exists. Until the proof holds nothing
   but the secrets file is read, and the body is only hashed, never parsed.
2. *Limit.* A proved sender has its own allowance for each trigger, which its
   refused requests use up too. Requests without proof share one other count, so
   strangers cannot spend the sender's allowance, nor learn a name from a limit.
3. *Event.* The settings are read again, the event is on disk
   (:func:`garuda.triggers.dispatch.accept`) and only then is it answered. The
   flow starts in a thread of its own.

An event's key is the sender's delivery id. Without one it is the body's hash and
the time that body was first seen; that time is on disk before the event is, so
the same body within :data:`REPEAT_SEC` gives the same key after a crash, a
restart or in a second listener.
"""

from __future__ import annotations

import collections
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from garuda.runtime import strict_store as ss
from garuda.triggers import dispatch, settings, timer
from garuda.triggers.sources import Event
from garuda.triggers.store import TriggerStore

REQUESTS_PER_MINUTE = 60
#: The same body without a delivery id is a repeat for this long after it first came.
REPEAT_SEC = 600
#: Headers a sender may name its delivery in, and the start of the event's key.
DELIVERY_HEADERS = (("x-github-delivery", "github"), ("idempotency-key", "id"))
_DELIVERY = re.compile(r"[\x21-\x7e]{1,200}")
_FOLDER, _SECRETS = "webhook", "secrets.json"
_SEEN = "webhook.json"


@dataclass(frozen=True)
class Answer:
    status: int
    body: dict
    headers: dict = field(default_factory=dict)


def refusal(status: int, code: str, message: str, **headers) -> Answer:
    return Answer(status, {"error": {"code": code, "message": message}},
                  {name.replace("_", "-"): str(value) for name, value in headers.items()})


#: The one answer to an unknown trigger, a wrong secret and no secret at all.
UNAUTHORIZED = refusal(401, "webhook.unauthorized",
                       "No such webhook, or the secret or signature is missing or wrong.",
                       WWW_Authenticate="Bearer")


# -- secrets -------------------------------------------------------------------------------

def _read_secrets(directory_fd: int) -> dict[str, str]:
    try:
        os.stat(_SECRETS, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return {}
    try:
        document = json.loads(ss.read_private_bytes(directory_fd, _SECRETS))
        found = document["secrets"] if document["version"] == 1 else None
    except (ValueError, KeyError, TypeError):
        found = None
    if not isinstance(found, dict) or not all(isinstance(s, str) and len(s) >= 32
                                              for s in found.values()):
        raise ss.CorruptRecord("the webhook secrets file is not one Garuda wrote; refusing")
    return found


def load_secrets(root: Path) -> dict[str, str]:
    """Every trigger's secret, in one read: it takes as long for any name."""
    try:
        fd = os.open(root / _FOLDER, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise ss.StorageUnavailable(f"cannot open the webhook secrets: {exc.strerror}") from None
    try:
        return _read_secrets(fd)
    finally:
        os.close(fd)


def make_secret(root: Path, name: str, *, replace: bool = False) -> str | None:
    """A new secret for ``name``, or None when it has one and ``replace`` is not set."""
    folder = root / _FOLDER
    with ss.exclusive_lock(folder) as fd:
        for leftover in folder.glob(f".{_SECRETS}.*.tmp"):  # from a write that failed
            leftover.unlink(missing_ok=True)
        found = _read_secrets(fd)
        if name in found and not replace:
            return None
        secret = secrets.token_urlsafe(32)
        ss.write_locked_document(fd, folder / _SECRETS,
                                 {"version": 1, "secrets": {**found, name: secret}})
    return secret


def _equal(given: str, expected: str) -> bool:
    """Constant time, and the same for a guess of any length."""
    return hmac.compare_digest(hashlib.sha256(given.encode("utf-8", "replace")).digest(),
                               hashlib.sha256(expected.encode()).digest())


def has_proof(headers: dict[str, str]) -> bool:
    return "authorization" in headers or "x-hub-signature-256" in headers


def proved(secret: str, headers: dict[str, str], body: bytes) -> bool:
    """A bearer token or a signature of the body; when both are sent, both must be right."""
    checks = []
    if (sent := headers.get("authorization")) is not None:
        scheme, _, token = sent.partition(" ")
        checks.append(_equal(token.strip(), secret) and scheme.lower() == "bearer")
    if (sent := headers.get("x-hub-signature-256")) is not None:
        signature = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        checks.append(_equal(sent, f"sha256={signature}"))
    return bool(checks) and all(checks)


# -- limits --------------------------------------------------------------------------------

class Allowance:
    """At most :data:`REQUESTS_PER_MINUTE` in any 60 seconds."""

    def __init__(self, clock):
        self._clock, self._times = clock, collections.deque()

    def take(self) -> int:
        """0 when there was room for one more; else the seconds until there is."""
        now = self._clock()
        while self._times and now - self._times[0] >= 60:
            self._times.popleft()
        if len(self._times) >= REQUESTS_PER_MINUTE:
            return max(1, int(60 - (now - self._times[0])) + 1)
        self._times.append(now)
        return 0


# -- requests ------------------------------------------------------------------------------

def _not_json(value: str):
    raise ValueError(f"{value} is not JSON")


def _json_type(value: str) -> bool:
    kind = value.partition(";")[0].strip().lower()
    return kind == "application/json" or (kind.startswith("application/") and kind.endswith("+json"))


def _say(line: str) -> None:
    with contextlib.suppress(OSError, ValueError):  # a closed terminal stops nothing
        print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {line}", flush=True)


class Receiver:
    """Safe to call from many threads at once."""

    def __init__(self, root: Path, *, clock=time.time, elapsed=time.monotonic,
                 start=dispatch.start_next, say=_say):
        self.store = TriggerStore(root)
        self._clock, self._elapsed, self._start_next, self._say = clock, elapsed, start, say
        self._decoy = secrets.token_urlsafe(32)
        self._lock = threading.Lock()
        self._allowances: dict[str, Allowance] = {}  # only of proved senders
        self._strangers = Allowance(elapsed)
        self._told_strangers: float | None = None
        self._starters: set[threading.Thread] = set()

    def unproved(self, answer: Answer) -> Answer:
        """Count a request that proved nothing. The count is one for all names."""
        with self._lock:
            wait, now = self._strangers.take(), self._elapsed()
            tell = self._told_strangers is None or now - self._told_strangers >= 60
            if tell:
                self._told_strangers = now
        if tell:
            self._say(f"refused a request without proof of its sender ({answer.status}); "
                      "said at most once a minute")
        return self._too_many(wait) if wait else answer

    @staticmethod
    def _too_many(wait: int) -> Answer:
        return refusal(429, "webhook.too_many", f"More than {REQUESTS_PER_MINUTE} requests in a "
                       "minute.", Retry_After=wait)

    def receive(self, name: str, headers: dict[str, str], body: bytes) -> Answer:
        """Answer one request. ``headers`` has lower-case names, each once."""
        try:
            known = load_secrets(self.store.root)
        except (ss.StorageError, OSError) as exc:
            self._say(f"problem: {type(exc).__name__}: {exc}")
            return self.unproved(refusal(503, "webhook.unavailable", "Try again later."))
        # The same work for a name that does not exist as for one that does.
        if not proved(known.get(name, self._decoy), headers, body):
            return self.unproved(UNAUTHORIZED)
        with self._lock:
            wait = self._allowances.setdefault(name, Allowance(self._elapsed)).take()
        if wait:
            return self._too_many(wait)
        try:
            answer = self._deliver(name, known, headers, body)
        except dispatch.Refused as exc:
            answer = refusal(503, exc.code, "Not accepted now; send it again later.")
        except settings.TriggerSettingsError as exc:
            self._say(f"problem: settings: {exc}")
            answer = refusal(503, "settings.invalid", "Not accepted now; send it again later.")
        except (ss.StorageError, OSError) as exc:
            self._say(f"problem: {name}: {type(exc).__name__}: {exc}")
            answer = refusal(503, "triggers.record_unusable", "Not stored; send it again later.")
        if "error" in answer.body:
            self._say(f"{name}: refused: {answer.body['error']['code']}")
        return answer

    def _deliver(self, name: str, known: dict, headers: dict[str, str], body: bytes) -> Answer:
        from garuda.context.redact import register_secret

        if not _json_type(headers.get("content-type", "")):
            return refusal(415, "webhook.not_json", "Send JSON with Content-Type: application/json.")
        try:
            content = json.loads(body.decode("utf-8"), parse_constant=_not_json)
            # Written out again, so a secret hidden in \u escapes is seen by the redaction.
            data = json.dumps(content, ensure_ascii=False, indent=1)
        except (ValueError, RecursionError):
            return refusal(400, "webhook.not_json", "The body is not valid JSON.")
        kind, delivery = next(((kind, headers[header]) for header, kind in DELIVERY_HEADERS
                               if header in headers), (None, None))
        if delivery is not None and (_DELIVERY.fullmatch(delivery) is None
                                     or any(secret in delivery for secret in known.values())):
            return refusal(400, "webhook.bad_delivery_id",
                           "The delivery id must be 1 to 200 visible ASCII characters.")
        trigger = settings.load().get(name)
        if trigger is None or trigger.source.name != "webhook":
            return UNAUTHORIZED  # its secret is left over from an earlier trigger
        if headers.get("x-github-event") == "ping":  # GitHub's test when a webhook is made
            return Answer(200, {"status": "ignored", "reason": "a ping starts nothing"})
        if not trigger.source.matches(trigger.spec, content):
            return Answer(200, {"status": "ignored", "reason": "it does not match `when`"})
        if not timer.enabled(self.store.root):
            raise dispatch.Refused("triggers.disabled", "triggers are off")
        now = self._clock()
        if delivery is not None:
            key, summary = f"{kind}:{delivery}", f"webhook delivery {delivery}"
        else:
            digest = hashlib.sha256(body).hexdigest()
            key = f"body:{digest}:{self._first_seen(name, digest, now)}"
            summary = f"webhook body {digest[:12]}"
        for secret in known.values():  # a body that repeats one must not put it on disk
            register_secret(secret)
        claim = dispatch.accept(self.store, trigger, Event(key, summary, data=data), now=now)
        if claim.state == "queued":  # a repeat too: whoever stored the first may have died
            self._start(trigger)
        if not claim.new:
            return Answer(200, {"status": "repeat", "event": claim.id})
        self._say(f"{name}: event {claim.id} {claim.state}")
        return Answer(202, {"status": claim.state, "event": claim.id})

    def _first_seen(self, name: str, digest: str, now: float) -> int:
        """When this body first came, in ms, if that is under ten minutes ago; else now."""
        directory = self.store.directory(name)
        path = directory / _SEEN
        with ss.exclusive_lock(directory) as fd:
            seen = (ss.read_document(path, versions=(1,)) or {"bodies": {}}).get("bodies")
            if not isinstance(seen, dict) or not all(type(at) is int for at in seen.values()):
                raise ss.CorruptRecord(f"{path} is not one Garuda wrote; refusing")
            ms = int(now * 1000)
            seen = {body: at for body, at in seen.items() if abs(ms - at) < REPEAT_SEC * 1000}
            if digest not in seen:
                seen[digest] = ms
                for leftover in directory.glob(f".{_SEEN}.*.tmp"):  # from a write that failed
                    leftover.unlink(missing_ok=True)
                ss.write_locked_document(fd, path, {"version": 1, "bodies": seen})
            return seen[digest]

    # -- starting --------------------------------------------------------------------------

    def _start(self, trigger) -> None:
        """Start the flow without making the sender wait: it can take 20 seconds."""
        def run():
            try:
                if (event := self._start_next(self.store, trigger)) is not None:
                    self._say(f"{trigger.name}: started {event}")
            except Exception as exc:  # noqa: BLE001 - the event is stored; the next tick starts it
                self._say(f"problem: {trigger.name}: not started yet: {type(exc).__name__}: {exc}")
            finally:
                with self._lock:
                    self._starters.discard(threading.current_thread())

        thread = threading.Thread(target=run, daemon=True)
        with self._lock:
            self._starters.add(thread)
        thread.start()

    def close(self, seconds: float = 5) -> None:
        """Give starts that are under way a moment. A flow has its own process and goes on."""
        deadline = time.monotonic() + seconds
        with self._lock:
            starters = list(self._starters)
        for thread in starters:
            thread.join(max(0, deadline - time.monotonic()))
