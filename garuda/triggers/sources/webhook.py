"""Webhooks: another service says that something happened.

``on: {webhook: {when: {status: failed}}}``. ``when`` is optional and compares
top-level fields of the JSON body exactly, type included. Nothing is polled:
``garuda triggers serve`` (:mod:`garuda.triggers.listener`) receives the requests
and :mod:`garuda.triggers.webhooks` decides what each one means.

These settings are copied into the trigger's record, so a secret is refused here.
``garuda triggers webhook NAME`` makes the secret and keeps it in a file of its own.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from garuda.triggers.sources import Source

DEFAULT_PORT = 8775
MAX_FIELDS = 20
#: A value shaped like a secret: asks the redaction rules about a field's name alone.
_SHAPED = "Aa1" * 8


@dataclass(frozen=True)
class Spec:
    #: ``(field, value)`` pairs that must all match.
    when: tuple[tuple[str, object], ...] = ()


def _refuse_secret(field: str, value) -> None:
    from garuda.context.redact import field_is_secret, redact_text

    if isinstance(value, str) and (field_is_secret(field, _SHAPED) or redact_text(value)[1]):
        raise ValueError(f"when.{field} looks like a secret, and this file is no place for one; "
                         "`garuda triggers webhook NAME` makes the secret that proves the sender")


class WebhookSource(Source):
    name = "webhook"

    def parse(self, raw) -> Spec:
        if not isinstance(raw, dict):
            raise ValueError("must be a mapping: {} for every request, or {when: {status: failed}}")
        unknown = sorted(str(key) for key in raw if key != "when")
        if unknown:
            raise ValueError(f"unknown key(s) {', '.join(unknown)}; use when. A secret never goes in "
                             "this file: `garuda triggers webhook NAME` makes it")
        if "when" not in raw:
            return Spec()
        when = raw["when"]
        if not isinstance(when, dict) or not 0 < len(when) <= MAX_FIELDS:
            raise ValueError(f"when must be a mapping of 1 to {MAX_FIELDS} fields, such as "
                             "{status: failed}")
        for field, value in when.items():
            if not isinstance(field, str):
                raise ValueError("a field name in when must be text; put it in quotes")
            if (value is not None and type(value) not in (str, int, float, bool)
                    or isinstance(value, float) and not math.isfinite(value)):
                raise ValueError(f"when.{field} must be text, a number, true, false or null")
            _refuse_secret(field, value)
        return Spec(tuple(when.items()))

    def describe(self, spec: Spec) -> str:
        if not spec.when:
            return "webhook"
        return "webhook when " + ", ".join(f"{field} = {json.dumps(value, ensure_ascii=False)}"
                                           for field, value in spec.when)

    def matches(self, spec: Spec, body) -> bool:
        """Whether every field of ``when`` is in ``body`` with that type and value."""
        if not spec.when:
            return True
        return isinstance(body, dict) and all(
            field in body and type(body[field]) is type(value) and body[field] == value
            for field, value in spec.when)

    def add_commands(self, subparsers) -> None:
        serve = subparsers.add_parser("serve", help="Receive webhooks on this computer")
        serve.add_argument("--host", default="127.0.0.1",
                           help="Local address to listen on (default 127.0.0.1); others are refused")
        serve.set_defaults(source_command=_serve)
        address = subparsers.add_parser(
            "webhook", help="Print a webhook trigger's address; the first time, make its secret")
        address.add_argument("name", help="Trigger name")
        address.add_argument("--new-secret", action="store_true",
                             help="Replace the secret; the old one stops working at once")
        address.set_defaults(source_command=_webhook)
        for parser in (serve, address):
            parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                                help=f"Port of the listener (default {DEFAULT_PORT})")
            parser.add_argument("--root", help="Private trigger store (operator override)")


def _root(args) -> Path:
    from garuda.triggers.store import default_root

    return Path(args.root).expanduser().absolute() if args.root else default_root()


def _serve(args) -> int:
    from garuda.triggers import listener, settings

    settings.refuse_project_block(Path.cwd())
    try:
        settings.load()
    except settings.TriggerSettingsError as exc:  # read again for every request, so it can be fixed
        print(f"[garuda] every request is refused until this is fixed: {exc}", flush=True)
    return listener.serve(_root(args), args.host, args.port)


def _webhook(args) -> int:
    from garuda.triggers import settings, timer, webhooks
    from garuda.triggers.dispatch import Refused

    settings.refuse_project_block(Path.cwd())
    trigger = settings.load().get(args.name)
    if trigger is None:
        raise Refused("triggers.unknown", f"no trigger named {args.name!r} in your settings")
    if trigger.source.name != "webhook":
        raise Refused("triggers.not_webhook", f"{args.name} starts on {trigger.source.name}, not on "
                      "a webhook")
    root = _root(args)
    secret = webhooks.make_secret(root, args.name, replace=args.new_secret)
    print(f"address: http://127.0.0.1:{args.port}/hooks/{args.name}")
    if secret is not None:
        print(f"secret:  {secret}")
        print("Copy the secret now: it is not shown again. Send it as `Authorization: Bearer "
              "SECRET`, or give it\nto the service as its signing secret (GitHub: Secret).")
        if args.new_secret:
            print("Any older secret of this trigger no longer works.")
    else:
        print("secret:  made earlier and not shown again; --new-secret replaces it")
    if not timer.enabled(root):
        print("Triggers are off: requests are refused until `garuda triggers enable`.")
    return 0


SOURCE = WebhookSource()
