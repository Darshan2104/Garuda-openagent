"""``garuda triggers serve``: the small HTTP server that receives webhooks.

It listens on this computer only; a tunnel the user sets up brings requests from
elsewhere, so every request may be a stranger's. One request per connection, and
nothing about it is guessed: a missing, repeated or odd length, a chunked body and a
repeated header are refused.

All reading has a time limit as a whole, so a byte now and then keeps nothing
open. When too many connections are being read the oldest is dropped, not the
newest: idle ones cannot keep out a sender whose request comes in one piece.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import re
import signal
import sys
from http import HTTPStatus
from pathlib import Path

from garuda.triggers import timer
from garuda.triggers.dispatch import Refused
from garuda.triggers.webhooks import UNAUTHORIZED, Answer, Receiver, has_proof, refusal

MAX_BODY = 1024 * 1024
MAX_HEAD = 32 * 1024
HEAD_SEC = 5
BODY_SEC = 20
#: GitHub waits ten seconds. The event may still be stored after this; a repeat is safe.
ANSWER_SEC = 9
#: Connections being read (each holds at most one body), and requests being answered.
MAX_READING = 64
MAX_ANSWERING = 64
_LINGER_SEC = 2
_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_PATH = re.compile(r"/hooks/([^/?#]+)")


class _Bad(Exception):
    def __init__(self, answer: Answer):
        self.answer = answer


def _bad(status: int, code: str, message: str, **headers) -> _Bad:
    return _Bad(refusal(status, code, message, **headers))


def parse_head(head: bytes) -> tuple[str, str, dict[str, str]]:
    """``(method, target, headers)``, or :class:`_Bad` for anything unclear."""
    first, *lines = head.decode("latin-1").removesuffix("\r\n\r\n").split("\r\n")
    parts = first.split(" ")
    if len(parts) != 3 or parts[2] not in ("HTTP/1.1", "HTTP/1.0"):
        raise _bad(400, "webhook.bad_request", "Not an HTTP/1.1 request.")
    headers: dict[str, str] = {}
    for line in lines:
        name, colon, value = line.partition(":")
        name = name.lower()
        if not colon or _TOKEN.fullmatch(name) is None or any(c in value for c in "\r\n\0"):
            raise _bad(400, "webhook.bad_request", "A header line is malformed.")
        if name in headers and name in _ONCE:
            raise _bad(400, "webhook.bad_request", f"The {name} header is sent twice.")
        headers[name] = value.strip(" \t")
    return parts[0], parts[1], headers


#: Headers that decide something here. Sent twice, it is unclear which one counts.
_ONCE = frozenset({"host", "origin", "content-length", "transfer-encoding", "content-type",
                   "authorization", "x-hub-signature-256", "x-github-delivery", "x-github-event",
                   "idempotency-key", "expect"})


def check_head(method: str, target: str, headers: dict[str, str]) -> tuple[str, int]:
    """``(trigger name, body length)``. Knows no trigger, so it can tell nobody about one."""
    if "origin" in headers:
        raise _bad(403, "webhook.browser", "Requests from a browser page are refused.")
    if method != "POST":
        raise _bad(405, "webhook.method", "Send a POST request.", Allow="POST")
    if (path := _PATH.fullmatch(target)) is None:
        raise _bad(404, "webhook.not_found", "Webhooks are at /hooks/NAME.")
    if "transfer-encoding" in headers or "content-length" not in headers:
        raise _bad(411, "webhook.length_required", "Send a Content-Length, not a chunked body.")
    if re.fullmatch(r"[0-9]{1,18}", headers["content-length"]) is None:
        raise _bad(400, "webhook.bad_request", "The Content-Length is not a number.")
    if (length := int(headers["content-length"])) > MAX_BODY:
        raise _bad(413, "webhook.too_large", f"The body is over {MAX_BODY} bytes.")
    if not has_proof(headers):
        raise _Bad(UNAUTHORIZED)
    return path[1], length


class Listener:
    def __init__(self, receiver: Receiver):
        self.receiver = receiver
        self._reading: dict[asyncio.Task, None] = {}
        self._answering = 0

    async def start(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self._connection, host, port, limit=MAX_HEAD, backlog=128)

    async def _connection(self, reader, writer) -> None:
        task = asyncio.current_task()
        if len(self._reading) >= MAX_READING:
            oldest = next(iter(self._reading))
            del self._reading[oldest]
            oldest.cancel()
        self._reading[task] = None
        try:
            whole = True
            try:
                request = await self._read(reader, writer)
                if request is None:
                    return
            except _Bad as exc:
                answer, whole = self.receiver.unproved(exc.answer), False
            else:
                self._reading.pop(task, None)
                answer = await self._answer(*request)
            await self._send(reader, writer, answer, whole)
        except (OSError, TimeoutError):
            pass  # the other side went away or does not read
        finally:
            self._reading.pop(task, None)
            writer.transport.abort()

    async def _read(self, reader, writer) -> tuple[str, dict[str, str], bytes] | None:
        try:
            async with asyncio.timeout(HEAD_SEC):
                head = await reader.readuntil(b"\r\n\r\n")
        except asyncio.IncompleteReadError:
            return None  # it hung up
        except TimeoutError:
            raise _bad(408, "webhook.too_slow", "The request took too long.") from None
        except asyncio.LimitOverrunError:
            raise _bad(431, "webhook.too_large", "The headers are too large.") from None
        method, target, headers = parse_head(head)
        name, length = check_head(method, target, headers)
        if headers.get("expect", "").lower() == "100-continue":
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        try:
            async with asyncio.timeout(BODY_SEC):
                return name, headers, await reader.readexactly(length)
        except asyncio.IncompleteReadError:
            raise _bad(400, "webhook.bad_request", "The body is shorter than its Content-Length."
                       ) from None
        except TimeoutError:
            raise _bad(408, "webhook.too_slow", "The request took too long.") from None

    async def _answer(self, name: str, headers: dict[str, str], body: bytes) -> Answer:
        if self._answering >= MAX_ANSWERING:
            return refusal(503, "webhook.busy", "Too busy; send it again.", Retry_After=2)
        self._answering += 1
        # Files and locks, so in a thread; a stuck disk must not stop the listener. The
        # count goes down when the thread is done, not when the sender got its answer.
        work = asyncio.get_running_loop().run_in_executor(None, self.receiver.receive,
                                                          name, headers, body)
        work.add_done_callback(self._answered)
        done, _ = await asyncio.wait({work}, timeout=ANSWER_SEC)
        if not done:
            return refusal(503, "webhook.busy", "Too slow; send it again.", Retry_After=2)
        if work.exception() is not None:
            return refusal(500, "webhook.internal", "The listener failed; its log says why.")
        return work.result()

    def _answered(self, work: asyncio.Future) -> None:
        self._answering -= 1
        if not work.cancelled() and (exc := work.exception()) is not None:
            print(f"[garuda] webhook request failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    async def _send(self, reader, writer, answer: Answer, whole: bool) -> None:
        body = json.dumps(answer.body).encode()
        lines = [f"HTTP/1.1 {answer.status} {HTTPStatus(answer.status).phrase}",
                 "Content-Type: application/json", f"Content-Length: {len(body)}",
                 "Cache-Control: no-store", "Connection: close",
                 *(f"{name}: {value}" for name, value in answer.headers.items())]
        async with asyncio.timeout(_LINGER_SEC):
            writer.write("\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body)
            await writer.drain()
            writer.write_eof()
            if whole:
                writer.close()
                await writer.wait_closed()
                return
            # Closing with unread data can make the system throw the answer away.
            while await reader.read(64 * 1024):
                pass


def local_address(host: str) -> str:
    """``host`` if it can only be reached from this computer; else it is refused."""
    if host == "localhost":
        return "127.0.0.1"
    with contextlib.suppress(ValueError):
        if ipaddress.ip_address(host).is_loopback:
            return host
    raise Refused("triggers.not_local", f"{host} is not a local address. The listener stays on this "
                  "computer; use a tunnel to reach it from the internet")


async def _run(root: Path, host: str, port: int) -> None:
    receiver, stop = Receiver(root), asyncio.Event()
    server = await Listener(receiver).start(host, port)
    for name in (signal.SIGINT, signal.SIGTERM):
        asyncio.get_running_loop().add_signal_handler(name, stop.set)
    bound = server.sockets[0].getsockname()[1]
    shown = f"[{host}]" if ":" in host else host
    print(f"[garuda] receiving webhooks on http://{shown}:{bound}/hooks/NAME", flush=True)
    if not timer.enabled(root):
        print("[garuda] triggers are off, so every request is refused; `garuda triggers enable` "
              "turns them on", flush=True)
    await stop.wait()
    server.close()
    await asyncio.to_thread(receiver.close)


def serve(root: Path, host: str, port: int) -> int:
    host = local_address(host)
    if not 0 <= port <= 65535:
        raise ValueError("--port must be from 0 to 65535")
    asyncio.run(_run(root, host, port))
    return 0
