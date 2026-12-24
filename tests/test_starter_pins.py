"""The five packaged starters' previews, digests, commands and refusals are pinned.

Each fingerprint below was computed on origin/main before the ``run-flow``
starter existed (commit 184702ee). A generic starter must not move what the five
existing starters preview, digest, show as their equivalent command or refuse.
Machine-specific values (temporary paths, inode identity, the server epoch)
are replaced by placeholders, and every digest is recomputed from its
canonical input, so a pin is equivalent to pinning the digest itself.
If a pin must change, the change in that starter's behaviour needs a review.
"""

import hashlib
import json
import os
import sys

import pytest
import yaml

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.scenarios.compile import compile_with_context
from garuda.scenarios.digests import digest
from garuda.scenarios.gateway import FlowStartGateway
from garuda.scenarios.service import RESOLUTION_ERRORS, StarterService

STARTERS = {
    "plan-change": {"goal": "Add status", "constraints": "Keep retries"},
    "plan-feedback": {"feedback": "Status is unclear", "desired": "Explain it"},
    "build-review": {"goal": "Add status", "requirements": "Deterministic tests"},
    "run-with-role": {"goal": "Add status", "options": {"name": "pin", "checks": ["pytest -q"]}},
    "ask-role": {"question": "Can status reuse the retry client?"},
}
REFUSALS = [
    ("plan-change", {"goal": "x", "options": {"checks": ["true"]}}),
    ("plan-change", {}),
    ("plan-change", {"goal": "x", "variant": "pair"}),
    ("plan-change", {"goal": "x", "flow": "pair"}),
    ("build-review", {"goal": "x", "variant": "pair"}),
    ("build-review", {"goal": "x", "variant": "elsewhere"}),
    ("run-with-role", {"goal": "x", "role": "missing"}),
    ("run-with-role", {"goal": "x", "role": "Bad Role"}),
    ("ask-role", {"question": "x", "options": {"checks": ["true"]}}),
    ("unknown-starter", {"goal": "x"}),
]
PINS = {
    "default": {
        # Moved on purpose (#651/#654, then #932, then the Claude login hint): the
        # built-in opencode manifest gained a version_pattern and a version_timeout_sec,
        # and the claude manifest's login instructions now say `claude auth login`;
        # each moves only plan.provenance.configuration_digest; every preview,
        # command and refusal is otherwise byte-identical.
        # Then the packaged research flow (#1003) adds one row to each preview's
        # configuration.flows listing; with that row removed every pin is unchanged.
        # Then the four packaged flows of #1135 add four rows the same way; with them
        # removed every pin is unchanged. Then gated-build (#1142) adds one row the
        # same way; with it removed every pin is unchanged. Then split-build-review
        # (#1136) adds one row the same way; with it removed every pin is unchanged.
        # Then orchestrate (#1241) adds one row the same way; with it removed every
        # pin is unchanged.
        "ask-role": "5c0b45214888bde8021e5807182854cea12fc55ed825912e6395a3ab0835c730",
        "build-review": "46e38d1fd5e533457c6ee0ce9373c690031d7892bb4af23dc79e948e88163164",
        "plan-change": "7852a441b867b8171467bb2c6a73a8a5eb2b59fd47443af600a1e0e38a2c7e66",
        "plan-feedback": "f31059f39b1d90b0d9589d0fd3d34b530c8dcf275c1228a5779fc026d1235b70",
        # A role that is not configured is refused with the same code; its message now names
        # the configured roles (`garuda init` would not define a mistyped one).
        "refusals": "1444920e2e3aa2dc92e579a357a871cad978be7c19d5c3841ae18f2d2a6b481b",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "4acfd6fb7a096e61e4b2bc689b549aefc0891cf79b1bd8cdef3ec0a80b10c6a3",
    },
    "checked": {
        # Moved on purpose (#651/#654, then #932, then the Claude login hint): the
        # built-in opencode manifest gained a version_pattern and a version_timeout_sec,
        # and the claude manifest's login instructions now say `claude auth login`;
        # each moves only plan.provenance.configuration_digest; every preview,
        # command and refusal is otherwise byte-identical.
        # Then the packaged research flow (#1003) adds one row to each preview's
        # configuration.flows listing; with that row removed every pin is unchanged.
        # Then the four packaged flows of #1135 add four rows the same way; with them
        # removed every pin is unchanged. Then gated-build (#1142) adds one row the
        # same way; with it removed every pin is unchanged. Then split-build-review
        # (#1136) adds one row the same way; with it removed every pin is unchanged.
        # Then orchestrate (#1241) adds one row the same way; with it removed every
        # pin is unchanged.
        "ask-role": "7dd14c7c8f99be3c4a8ebac8ac6966aef6b72ffefbb8b6d9115aaadb57e9e23e",
        "build-review": "10aff24b95dfe7bd656dd8bb648a5db7d5cb672503b1c927bdc9497209981e8a",
        "plan-change": "ebde357f5e60da76e5c74572633f94ec834d93020d2ef77b7b35ba71c92a0124",
        "plan-feedback": "14035ff0628bdfc803e1092a8629f300ab4c9d98f374726f14cc353d0e4c22e2",
        # A role that is not configured is refused with the same code; its message now names
        # the configured roles (`garuda init` would not define a mistyped one).
        "refusals": "1444920e2e3aa2dc92e579a357a871cad978be7c19d5c3841ae18f2d2a6b481b",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "c9a1abdd13074ca80a9588483ddfdcfd58dfbb748cbacba9c91e8d1aaeef0e09",
    },
}


class _Approvals:
    def make_handler(self, *_args):  # pragma: no cover - never started here
        raise AssertionError("pins never start a flow")


@pytest.fixture(params=["default", "checked"])
def pinned(request, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    ws = tmp_path / "workspace"
    ws.mkdir()
    config = {"version": 1, "roles": {
        role: {"harness": "native", "model_id": role + "/model"}
        for role in ("scout", "planner", "coder", "reviewer")}}
    if request.param == "checked":
        config["checks"] = [{"run": "python -m pytest -q"}]
    gy.user_path().write_text(yaml.safe_dump(config))
    return request.param, ws


def _normal(value, ws, identity):
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    replacements = {str(ws): "<workspace>", str(gy.user_path().parent): "<settings>",
                    os.environ["GARUDA_SESSIONS_DIR"]: "<sessions>",
                    os.environ["GARUDA_LEASES_DIR"]: "<leases>"}
    for old, new in replacements.items():
        text = text.replace(old, new)
    if identity is not None:
        text = text.replace(json.dumps(identity), '"<identity>"')
    return json.loads(text)


def _fingerprint(starter, ws):
    store = SessionStore()
    inputs = STARTERS[starter]
    plan, _context = compile_with_context(starter, inputs, ws, store=store)
    identity = plan.provenance["workspace_identity"]
    values = {key: value for key, value in plan.to_dict().items() if key != "digest"}
    assert plan.digest == digest(values)
    gateway = FlowStartGateway(store=store, workspaces=(ws,), max_permission="smart",
                               approvals=_Approvals())
    gateway.backend_available = True
    gateway.server_epoch = "0" * 32
    owned = gateway.preview(starter, inputs, ws)
    assert owned["authority"]["digest"] == digest(owned["authority"]["envelope"])
    cli = StarterService(store).preview(starter, inputs, ws)
    for preview in (owned, cli):
        assert preview["plan"]["digest"] == plan.digest
        preview["plan"].pop("digest")
    owned["authority"].pop("digest")
    library = next(row for row in StarterService(store).list(ws) if row["id"] == starter)
    document = {"plan": values, "owned": owned, "cli": cli, "library": library}
    return hashlib.sha256(json.dumps(_normal(document, ws, identity), sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def _refusals(ws):
    out = []
    for starter, inputs in REFUSALS:
        try:
            compile_with_context(starter, inputs, ws, store=SessionStore())
        except RESOLUTION_ERRORS as exc:
            out.append([starter, getattr(exc, "code", None), str(exc)])
        else:
            out.append([starter, "accepted", None])
    return out


def test_existing_starter_fingerprints_are_unchanged(pinned):
    name, ws = pinned
    computed = {starter: _fingerprint(starter, ws) for starter in STARTERS}
    computed["refusals"] = hashlib.sha256(json.dumps(
        _normal(_refusals(ws), ws, None)).encode()).hexdigest()
    assert computed == PINS.get(name)


def test_library_lists_exactly_the_five_existing_starters(pinned):
    _name, ws = pinned
    assert [row["id"] for row in StarterService(SessionStore()).list(ws)] == [
        "ask-role", "build-review", "plan-change", "plan-feedback", "run-with-role"]
