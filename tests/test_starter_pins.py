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
        "ask-role": "7954ae309570ee8ae0758af7810188196e0aefa1990085a26ef210fac13ea1b9",
        "build-review": "443534aea3183469ea2f25ea5940e968210f2723c070c9e1163a18125f0f0efd",
        "plan-change": "2bbfd88f229ad10615970c2475524e52713e03d1591cd705291085d72cc2e79f",
        "plan-feedback": "50b4591dd9824b4e17677d9246fa20f0c472bd036ee8003a87223639d04bb23a",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "bf061a9b0873468e8213a0dd1e7c333dddf51b1a4c8e6d1ce61f2f0ab5235e32",
    },
    "checked": {
        # Moved on purpose (#651/#654, then #932, then the Claude login hint): the
        # built-in opencode manifest gained a version_pattern and a version_timeout_sec,
        # and the claude manifest's login instructions now say `claude auth login`;
        # each moves only plan.provenance.configuration_digest; every preview,
        # command and refusal is otherwise byte-identical.
        "ask-role": "cdb0b822fbcfab21910b0c733c8fd73ee3816d1818690106a42e717005648420",
        "build-review": "5a43334ce074999412294dd3e96f26646e85ecbfd9019445cc8d9743b67a04e1",
        "plan-change": "6a5e04f0081f80d9639462605d72ecf0e94757e3c79afab7e4a11add780353f3",
        "plan-feedback": "584fbbbdef78b123be6e13545ddd17719a62ed9f70ec5a247fde2aad583b2327",
        "refusals": "299630589b6938fd618ec74c8ba70e8e2b156acb96fc706180223486b150be5e",
        # Moved on purpose: the session is named after the user's task (#886),
        # then the configuration_digest moves above.
        "run-with-role": "e8fa4df9f9f1bf3be6af9a090df62bc5f38d9796b678b1da697f0a3d2c484c10",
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
