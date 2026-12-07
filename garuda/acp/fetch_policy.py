"""Which ``fetch`` asks a delegate worker may have approved: public web URLs only.

:func:`public_fetch` is the predicate a delegate worker's kind policy
(:meth:`garuda.acp.broker.ApprovalBroker.allow_kinds`) applies to an ACP
``fetch`` ask. It reads the URL from the tool call's ``rawInput`` (``url`` or
``uri``, as claude-agent-acp's WebFetch asks carry it) and approves only:

* an ``http`` or ``https`` URL without userinfo (no ``user@``) and with a host;
* whose host is not an IP literal that is anything but globally routable
  (loopback, private, link-local, unspecified, multicast, reserved, shared,
  and the IPv4-mapped, 6to4 and Teredo forms of those), including the integer,
  hexadecimal, octal and short dotted forms a URL parser or ``inet_aton`` reads
  as IPv4 (``2130706433``, ``0x7f.1``, ``0177.0.0.1``, ``127.1``);
* and is not ``localhost``, a single-label name, or a name ending in
  ``.local``, ``.localhost``, ``.internal``, ``.lan`` or ``.home.arpa``.

A fetch ask without a URL (a web search with a query) is approved. A URL that
cannot be read is refused. Names are never resolved: a public name that
resolves to a private address is not detected (a stated limit of the
guardrail). Every answer carries a short reason, recorded with the decision.
"""

from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

#: Name suffixes that are never public.
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home.arpa")
#: The rawInput keys a fetch ask's URL may come in.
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


def public_fetch(tool_call) -> tuple[bool, str]:
    """``(allowed, reason)`` for a ``fetch`` ask under the delegate policy."""
    raw = tool_call.get("rawInput") if isinstance(tool_call, dict) else None
    keys = [key for key in URL_KEYS if isinstance(raw, dict) and key in raw]
    if not keys:
        return True, "a fetch request without a URL (a web search)"
    for key in keys:
        why = url_refusal(raw[key])
        if why:
            return False, f"fetch refused: {why}"
    return True, "a public http(s) URL"
