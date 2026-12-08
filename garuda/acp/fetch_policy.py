"""Which ``fetch`` asks a delegate worker may have approved: public web URLs only.

:func:`public_fetch` is the predicate a delegate worker's kind policy
(:meth:`garuda.acp.broker.ApprovalBroker.allow_kinds`) applies to an ACP
``fetch`` ask. It does not rely on the request's key names: every URL the ask
names is a candidate (``rawInput.url``/``uri`` whatever they hold, any URL
written in any string inside ``rawInput``, and any URL in the ``title``, where
Claude writes ``Fetch https://...`` or ``Search "query"``), and every candidate
must be:

* an ``http`` or ``https`` URL without userinfo (no ``user@``) and with a host;
* whose host is not an IP literal that is anything but globally routable
  (loopback, private, link-local, unspecified, multicast, reserved, shared,
  and the IPv4-mapped, 6to4 and Teredo forms of those), including the integer,
  hexadecimal, octal and short dotted forms a URL parser or ``inet_aton`` reads
  as IPv4 (``2130706433``, ``0x7f.1``, ``0177.0.0.1``, ``127.1``);
* and is not ``localhost``, a single-label name, or a name ending in
  ``.local``, ``.localhost``, ``.internal``, ``.lan`` or ``.home.arpa``.

A fetch ask that names no URL anywhere (a web search) is approved; a search whose
query contains a URL is checked like a fetch. Any other scheme (``file:``,
``ftp:``) and a URL that cannot be read are refused, and so is a request too large
or too deep to search (:data:`MAX_DEPTH`, :data:`MAX_STRINGS`,
:data:`MAX_TEXT_CHARS`). Names are never resolved: a public name that
resolves to a private address is not detected (a stated limit of the
guardrail). Every answer carries a short reason, recorded with the decision.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

#: Name suffixes that are never public.
PRIVATE_SUFFIXES = (".local", ".localhost", ".localdomain", ".internal", ".lan", ".home.arpa")
#: A host as written, before any mapping: ASCII letters, digits, hyphens and dots.
_ASCII_HOST = re.compile(r"[a-z0-9.-]+")
#: The rawInput keys checked as URLs whatever they hold.
URL_KEYS = ("url", "uri")
MAX_URL_CHARS = 4096
_NUMBER = re.compile(r"(0x[0-9a-f]*|[0-9]+)", re.I)



def _ipv4_number(host: str):
    """``host`` as ``inet_aton``/WHATWG read a numeric IPv4 host, or ``None`` when it
    is a name; ``False`` when it looks numeric but is no valid address."""
    parts = host.split(".")
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if not parts or not _NUMBER.fullmatch(parts[-1]):
        return None  # the last label is not numeric: a name
    if len(parts) > 4 or not all(_NUMBER.fullmatch(p) for p in parts):
        return False
    values = []
    for part in parts:
        if part.lower().startswith("0x"):
            values.append(int(part[2:] or "0", 16))
        elif len(part) > 1 and part.startswith("0"):
            if not re.fullmatch(r"[0-7]+", part):
                return False
            values.append(int(part, 8))
        else:
            values.append(int(part))
    *head, last = values
    if any(v > 255 for v in head) or last >= 256 ** (4 - len(head)):
        return False
    number = last
    for position, value in enumerate(head):
        number += value << (8 * (3 - position))
    return ipaddress.IPv4Address(number)


def _ip_refusal(address) -> str | None:
    if isinstance(address, ipaddress.IPv6Address):
        for embedded in (address.ipv4_mapped, address.sixtofour,
                         (address.teredo or (None, None))[1]):
            if embedded is not None and _ip_refusal(embedded):
                return "an IPv6 address that embeds a non-public IPv4 address"
    if (not address.is_global or address.is_multicast or address.is_loopback
            or address.is_private or address.is_link_local or address.is_unspecified
            or address.is_reserved):
        return f"a non-public IP address ({address})"
    return None


def url_refusal(url) -> str | None:
    """Why ``url`` is not a public web URL a worker may fetch, or ``None``."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_CHARS:
        return "the URL cannot be read"
    if any(ord(c) < 33 or c == "\\" for c in url):
        return "the URL contains whitespace, control characters or a backslash"
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018 - a bad port raises
    except ValueError:
        return "the URL cannot be read"
    if parts.scheme.lower() not in ("http", "https"):
        return "only http and https URLs are allowed"
    if "@" in parts.netloc:
        return "a URL with userinfo is not allowed"
    if not host:
        return "the URL has no host"
    bracketed = parts.netloc.rpartition("@")[2].startswith("[")
    if not bracketed and not _ASCII_HOST.fullmatch(host.lower()):
        # A harness's URL parser maps Unicode hosts (IDNA/UTS46: full-width digits,
        # ideographic dots, circled letters) to hosts this check never saw; an
        # internationalized name is fetched by its ASCII (xn--) form instead.
        return "the host is not plain ASCII (use the xn-- form of an internationalized name)"
    host = host.rstrip(".").lower()
    if not host:
        return "the URL has no host"
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        address = None
    if address is None and ":" not in host:
        number = _ipv4_number(host)
        if number is False:
            return "the host looks numeric but is not a valid address"
        address = number
    elif address is None:
        return "the URL cannot be read"
    if address is not None:
        return _ip_refusal(address)
    if host == "localhost" or "." not in host:
        return "a local or single-label host name"
    if host.endswith(PRIVATE_SUFFIXES):
        return "a private host name"
    return None


#: A URL written anywhere in a request (best effort): ``scheme://``, ``scheme:/`` and
#: ``scheme:\\`` with any letters before them, or ``file:`` in any form. A schemeless
#: ``host:port/path`` in free text is not found (a stated limit).
_URL_IN_TEXT = re.compile(r"(?:[a-z][a-z0-9+.-]{0,30}:(?://|/|\\\\|\\)|file:)[^\s\"'<>`]*",
                          re.I)
#: Bounds of what is searched for URLs; a request past them is refused.
MAX_DEPTH = 8
MAX_STRINGS = 500
MAX_TEXT_CHARS = 200_000


class _TooLarge(Exception):
    pass


def _strings(value, depth: int, out: list[str], budget: list[int]) -> None:
    if depth > MAX_DEPTH:
        raise _TooLarge
    if isinstance(value, str):
        budget[0] += len(value)
        if len(out) >= MAX_STRINGS or budget[0] > MAX_TEXT_CHARS:
            raise _TooLarge
        out.append(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            _strings(key, depth + 1, out, budget)
            _strings(item, depth + 1, out, budget)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _strings(item, depth + 1, out, budget)


def url_candidates(tool_call) -> list:
    """Every URL a fetch ask names: ``rawInput.url``/``uri`` (whatever they hold), every
    URL written in any string inside ``rawInput`` (any key, any depth) and in the
    ``title``. Raises :class:`_TooLarge` past the bounds."""
    raw = tool_call.get("rawInput") if isinstance(tool_call, dict) else None
    title = tool_call.get("title") if isinstance(tool_call, dict) else None
    found: list = [raw[key] for key in URL_KEYS if isinstance(raw, dict) and key in raw]
    texts: list[str] = []
    budget = [0]
    _strings(raw, 0, texts, budget)
    _strings(title, 0, texts, budget)
    for text in texts:
        for match in _URL_IN_TEXT.finditer(text):
            found.append(match.group(0).rstrip(".,;:!?)]}'\""))
    return found


def public_fetch(tool_call) -> tuple[bool, str]:
    """``(allowed, reason)`` for a ``fetch`` ask under the delegate policy.

    Fails closed without relying on the request's key names: every URL candidate
    (:func:`url_candidates`) must be a public http(s) URL; a request naming no URL
    anywhere is a search and is allowed; one too large or deep to search is refused.
    """
    try:
        candidates = url_candidates(tool_call)
    except _TooLarge:
        return False, "fetch refused: the request is too large or too deep to check"
    if not candidates:
        return True, "a fetch request without a URL (a web search)"
    for url in candidates:
        why = url_refusal(url)
        if why:
            return False, f"fetch refused: {why}"
    return True, "a public http(s) URL"
