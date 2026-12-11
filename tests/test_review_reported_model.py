"""Review independence by the model the harness reports (#1049).

The reviewer and the coder run on the same runtime with different configured
models. The scripted launcher stores each step session's meta with the usage
summary an ACP harness's usage updates leave, so the reports are fakes.
"""

import json
import uuid

import pytest

from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import review as rv
from garuda.flows.engine import StepResult
from tests.test_flow_review import APPROVE, _config, _run, repo  # noqa: F401
from tests.test_flows import _block


class Reporting:
    """Each step reports ``models[step_id]`` (``None``: the harness reports nothing)."""

    def __init__(self, models):
        self.models = models
        self.sequence = []

    async def __call__(self, launch):
        self.sequence.append((launch.step_id, launch.attempt))
        sid = str(uuid.uuid4())
        model = self.models.get(launch.step_id)
        if model is not None:
            store = SessionStore()
            path = store.session_dir(sid)
            path.mkdir(parents=True, exist_ok=True)
            (path / "meta.json").write_text(json.dumps({"session_id": sid, "usage_summary": {
                "version": 1, "segments": [{"segment": "acp", "reports": 1, "model": model}]}}))
        if launch.step_id == "plan":
            return StepResult(sid, True, _block("plan", "do it"))
        if launch.step_id == "build":
            return StepResult(sid, True, _block("patch", "patch"))
        return StepResult(sid, True, _block("review", APPROVE))


def _flagged(**review):
    return _config(max_rounds=0, **review)


def _independence(result):
    return SessionStore().load_meta(result.flow_session)["review"]["independence"]


async def test_a_reviewer_reporting_the_coders_model_is_not_independent(repo):  # noqa: F811
    script = Reporting({"build": "claude-sonnet-5-5", "review": "anthropic/claude-sonnet-5-5"})
    result = await _run(repo, script, _flagged(verify_reported_model=True)).run()
    assert result.stopped is not None and result.stopped.code == "flow.review_not_independent"
    assert "reported model anthropic/claude-sonnet-5-5" in str(result.stopped)
    meta = SessionStore().load_meta(result.flow_session)
    assert meta["review"]["status"] == "review_not_independent"
    reported = meta["review"]["independence"]["reported"]
    assert reported["verify"] is True and reported["check"] == "done"
    assert reported["matched"] == [{"runtime": "native", "reviewer_model": "anthropic/claude-sonnet-5-5",
                                    "reviewed_model": "claude-sonnet-5-5", "attempt": 1}]
    # the configured models differ, so each session's report is a mismatch
    assert reported["reviewer"]["model_mismatch"] and reported["reviewed"][0]["model_mismatch"]
    assert "review_approvals" not in meta or "build" not in meta["review_approvals"]


async def test_flag_off_keeps_todays_decision_and_records_the_facts(repo):  # noqa: F811
    script = Reporting({"build": "claude-sonnet-5-5", "review": "claude-sonnet-5-5"})
    result = await _run(repo, script, _flagged()).run()
    assert result.completed and result.stopped is None
    independence = _independence(result)
    assert independence["policy"] == "required" and independence["decision"] == "independent"
    assert independence["reported"]["verify"] is False
    assert independence["reported"]["matched"][0]["reviewer_model"] == "claude-sonnet-5-5"
    approval = SessionStore().load_meta(result.flow_session)["review_approvals"]["build"]
    assert approval["status"] == "review_approved"
    assert approval["policy"] == {"by": "reviewer", "max_rounds": 0}
    assert "verify_reported_model" not in gy.parse(_flagged())["flows"]["pbr"]["steps"][1]["review"]


@pytest.mark.parametrize("models", [{"build": "claude-sonnet-5-5"}, {"review": "claude-sonnet-5-5"},
                                    {}])
async def test_an_unknown_reported_model_never_blocks(repo, models):  # noqa: F811
    result = await _run(repo, Reporting(models), _flagged(verify_reported_model=True)).run()
    assert result.completed and result.stopped is None
    reported = _independence(result)["reported"]
    assert reported["check"] == "not_possible" and reported["matched"] == []
    assert "unknown" in (reported["reviewer"]["reported"], reported["reviewed"][0]["reported"])


@pytest.mark.parametrize("a, b, same", [
    ("sonnet", "claude-sonnet-5-5", True),
    ("claude-sonnet-5-5", "anthropic/claude-sonnet-5-5", True),
    ("claude-sonnet-5-5-20261101", "Claude-Sonnet-5.5", True),
    ("claude-sonnet-5-5[1m]", "claude-sonnet-5-5", True),
    ("claude-sonnet-5-5", "claude-opus-5-5", False),
    ("c/1", "r/1", False),
    ("1", "c/1", False),
    ("", "sonnet", False),
    (None, None, False),
])
def test_one_normalisation_rule_for_model_names(a, b, same):
    assert rv.same_model(a, b) is same and rv.same_model(b, a) is same


async def test_an_alias_is_not_a_mismatch_and_a_different_model_is_shown(repo, monkeypatch,  # noqa: F811
                                                                         capsys):
    config = _flagged()
    config["roles"]["coder"]["model_id"] = "claude-sonnet-5-5"
    config["roles"]["reviewer"]["model_id"] = "gpt-6"
    script = Reporting({"build": "sonnet", "review": "fake-model-1"})
    result = await _run(repo, script, config).run()
    assert result.completed
    reported = _independence(result)["reported"]
    assert reported["reviewed"][0]["model_mismatch"] is False
    assert reported["reviewer"]["model_mismatch"] is True and reported["matched"] == []

    from tests.test_runtime_cli import _main

    code, out = _main(monkeypatch, capsys, "flow", "show", result.flow_session,
                      "--workspace", str(repo))
    assert code == 0
    assert "model_mismatch: reviewer configured gpt-6, harness reported fake-model-1" in out
    assert "model_mismatch: reviewed" not in out


def test_the_packet_digest_does_not_change_with_the_flag():
    from tests.test_flow_prompting import FIXED_PACKET, MAIN_DIGEST

    flagged = {**FIXED_PACKET, "spec": {**FIXED_PACKET["spec"], "verify_reported_model": True}}
    assert rv.build_packet(**flagged)["digest"] == MAIN_DIGEST


def test_a_non_boolean_flag_is_refused():
    with pytest.raises(gy.GarudaConfigError, match="verify_reported_model"):
        gy.parse(_flagged(verify_reported_model="yes"))
