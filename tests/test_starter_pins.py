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
        # same way; with it removed every pin is unchanged.
        "ask-role": "da72d2d6a98fdc4a6e972f85344ee38f58c69ab74ae8df024c2d022d219406da",
        "build-review": "09766cd1044059836883905f2cf8768680d32095eb8d2d3f028c0a013c0dea31",
        "plan-change": "b643c47486742443e6c52cc75c2818b659f0af78123028ba269caeed7c57e270",
        "plan-feedback": "eedf5a33601b73e9414538703286ed77294a2601cc3afdb72700bdcf84f6e3bc",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "a2448b8644427d8342fc453850e2936dd9e32745d32a62a1fdae61e68cdc6e8f",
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
        # same way; with it removed every pin is unchanged.
        "ask-role": "e7214de99eeeed299fb7c331579e7e27e27a080560d1298afc74e6c674d417ac",
        "build-review": "ec3306837529b93412573eaf679afb74c9143f964bcbc476b352a3dbda7e2e10",
        "plan-change": "803c0653b080462920180b33972b9b39b079ff00358a81b3278b23f5ac8d4fed",
        "plan-feedback": "b5b1db7ba965adaaca569076e3956800ca00d05b6c8ada665cc0008ca9152228",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "bd6854fd19c4d9beec3a8dc47c96d8bec5eef6c680bc79c6a3d49290635468d0",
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
