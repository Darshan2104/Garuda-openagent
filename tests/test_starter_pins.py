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
        # removed every pin is unchanged.
        "ask-role": "bc655068eeccfcccbd21583a47c4c653dc5870be0ec9fa070d02223844130c65",
        "build-review": "7e20d267ac625d07b2c8ffae5152168d43a3d79b4765e6e8bbc8903e9c7315e5",
        "plan-change": "022ee2939bc2ae3a6b62a42525ac18cd6582062f41acb12dd85090177d6c45ee",
        "plan-feedback": "ed009609af4a30d315fde9937eade4dd044b312ce656185e7479fc10fc8d5cd8",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "b7f89a3d224c652a42d423a529e84f465adfeb5de972dc025074b73ce42a44a5",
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
        # removed every pin is unchanged.
        "ask-role": "bbc65438df1e567eb07370968a1ad2a025b626322a2d16f79fb7d9f43c508129",
        "build-review": "b7fb4d18d86c899716596b9b926b69c9c9daa64ab58385830ca2be526358c823",
        "plan-change": "05673ceddf6408d8e53cf55623e7b6ed479b5c0d4674ce49a0dd138cce071ca1",
        "plan-feedback": "70da2c34eb22e72ca271e8e7e6d7f9d3185f57e9040365238c684f4ee763a988",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "7583049c684013097b666b80fb0e0e41fd45bd7d244d1205001640fdfccb92b2",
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
