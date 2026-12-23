"""Flow design advice (#1208): pure rules, no harness, model or subprocess."""

import copy
import sys
import types

from garuda.config import flow_advice as fa
from garuda.config import garuda_yaml as gy
from garuda.core import acceptance_records
from garuda.flows.packaged import FLOWS

CODE = {c.split(".")[1]: c for c in fa.CODES}


def _flow(steps: str, extra: str = "", roles: str = "") -> dict:
    body = "".join(f"      {line}\n" for line in steps.strip("\n").splitlines())
    ext = "".join(f"    {line}\n" for line in extra.strip("\n").splitlines()) if extra else ""
    text = f"version: 1\n{roles}flows:\n  f:\n{ext}    steps:\n{body}"
    return gy.load_text(text)["flows"]["f"]


def _advise(flow, *, roles=None, external=(), checks=False, protections=False, name="f"):
    return fa.advise(name, flow, roles=roles or {}, external_roles=set(external),
                     checks_configured=checks, protections_on=protections)


def _hits(items, key):
    return {(i["flow"], i["step"]) for i in items if i["code"] == CODE[key]}


BUILD_NOTES = """
- {id: build, role: coder, outputs: [patch]}
- {id: notes, role: writer, write_policy: no-edits, inputs: [patch], outputs: [notes]}
"""
REVIEWED = """
- {id: build, role: coder, outputs: [patch], review: {by: reviewer}}
- {id: review, role: reviewer, inputs: [patch], outputs: [review]}
"""


def test_codes_are_the_six_in_order():
    assert list(fa.CODES) == ["advice.edit_unchecked", "advice.no_silence_limit",
                              "advice.output_unread", "advice.input_by_position",
                              "advice.review_not_independent", "advice.retry_keeps_edits"]


# rule 1
def test_edit_unchecked_triggers():
    assert _hits(_advise(_flow(BUILD_NOTES)), "edit_unchecked") == {("f", "build")}
    item = _advise(_flow(BUILD_NOTES))[0]
    assert "--check" in item["detail"] and "writer" in item["fix"]


def test_edit_unchecked_terminal_reviewer_not_covered_by_own_review():
    assert _hits(_advise(_flow(REVIEWED)), "edit_unchecked") == {("f", "review")}


def test_edit_unchecked_near_misses():
    assert not _hits(_advise(_flow(REVIEWED), roles={"reviewer": {"write_policy": "no-edits"}}),
                     "edit_unchecked")
    assert not _hits(_advise(_flow(BUILD_NOTES), checks=True), "edit_unchecked")
    assert not _hits(_advise(_flow(BUILD_NOTES), roles={"coder": {"permissions": "readonly"}}),
                     "edit_unchecked")
    assert not _hits(_advise(_flow(BUILD_NOTES), roles={"coder": {"write_policy": "no-edits"}}),
                     "edit_unchecked")
    checked = _flow("""
- {id: build, role: coder, outputs: [patch]}
- {id: gate, check: "pytest -q"}
""")
    assert not _hits(_advise(checked), "edit_unchecked")


def test_edit_unchecked_loop_back_to_check_is_covered():
    flow = _flow("""
- {id: build, role: coder, outputs: [patch]}
- {id: gate, check: "pytest -q", max_hops: 2, on_result: {check.failed: fix}}
- {id: fix, role: coder, outputs: [patch], on_result: {done: gate}}
""")
    assert not _hits(_advise(flow), "edit_unchecked")


def test_may_edit_rules():
    roles = {"ro": {"permissions": "readonly"}, "ne": {"write_policy": "no-edits"}}
    assert fa.may_edit({"role": "x"}, roles)
    assert not fa.may_edit({"role": "ro"}, roles)
    assert not fa.may_edit({"role": "ne"}, roles)
    assert not fa.may_edit({"role": "x", "write_policy": "no-edits"}, roles)
    assert not fa.may_edit({"parallel": ["x", "y"]}, roles)
    assert fa.may_edit({"delegate": {"mode": "edit", "lead": "x"}}, roles)
    assert not fa.may_edit({"delegate": {"mode": "read", "lead": "x"}}, roles)
    assert not fa.may_edit({"check": "true"}, roles)
    assert not fa.may_edit({"signoff": {"artifact": "plan"}}, roles)


# rule 2
WORK = "- {id: work, role: ext, write_policy: no-edits, outputs: [notes]}"


def test_no_silence_limit_triggers_and_near_misses():
    flow = _flow(WORK)
    assert _hits(_advise(flow, external={"ext"}), "no_silence_limit") == {("f", "work")}
    assert "ext" in _advise(flow, external={"ext"})[0]["detail"]
    assert not _hits(_advise(flow, external={"other"}), "no_silence_limit")
    assert not _hits(_advise(flow, external={"ext"}, protections=True), "no_silence_limit")
    assert not _hits(_advise(_flow(WORK, "limits: {deadline_min: 60}"), external={"ext"}),
                     "no_silence_limit")
    stepped = _flow("- {id: work, role: ext, write_policy: no-edits, outputs: [notes],"
                    " limits: {tool_silence_min: 30}}")
    assert not _hits(_advise(stepped, external={"ext"}), "no_silence_limit")
    long = _flow("- {id: work, role: ext, write_policy: no-edits, outputs: [notes],"
                 " long_run: {}}")
    assert not _hits(_advise(long, external={"ext"}), "no_silence_limit")


def test_no_silence_limit_ignores_review_by():
    items = _advise(_flow(REVIEWED), external={"reviewer"})
    assert ("f", "build") not in _hits(items, "no_silence_limit")


# rule 3
def test_output_unread():
    flow = _flow("""
- {id: audit, parallel: [a, b], outputs: [findings]}
- {id: merge, role: lead, write_policy: no-edits, outputs: [summary]}
""")
    assert _hits(_advise(flow), "output_unread") == {("f", "audit")}
    read = _flow("""
- {id: audit, parallel: [a, b], outputs: [findings]}
- {id: merge, role: lead, write_policy: no-edits,
   inputs: [{type: findings, from: audit}], outputs: [summary]}
""")
    assert not _hits(_advise(read), "output_unread")
    last = _flow("""
- {id: plan, role: p, write_policy: no-edits, outputs: [notes]}
- {id: build, role: coder, outputs: [patch]}
""")
    assert not _hits(_advise(last), "output_unread")


# rule 4
def _producers(second_from=""):
    inp = f"{{type: plan, from: {second_from}}}" if second_from else "plan"
    return f"""
- {{id: p1, role: p, write_policy: no-edits, outputs: [plan]}}
- {{id: p2, role: p, write_policy: no-edits, outputs: [plan]}}
- {{id: use, role: q, write_policy: no-edits, inputs: [{inp}], outputs: [notes]}}
"""


def test_input_by_position():
    items = _advise(_flow(_producers()))
    assert _hits(items, "input_by_position") == {("f", "use")}
    detail = next(i for i in items if i["code"] == CODE["input_by_position"])["detail"]
    assert detail.index("p1") < detail.index("p2")
    assert not _hits(_advise(_flow(_producers("p2"))), "input_by_position")
    one = _flow("""
- {id: p1, role: p, write_policy: no-edits, outputs: [plan]}
- {id: use, role: q, write_policy: no-edits, inputs: [plan], outputs: [notes]}
""")
    assert not _hits(_advise(one), "input_by_position")
    notes = _flow("""
- {id: n1, role: p, write_policy: no-edits, outputs: [notes]}
- {id: n2, role: p, write_policy: no-edits, outputs: [notes]}
- {id: use, role: q, write_policy: no-edits, inputs: [notes], outputs: [summary]}
""")
    assert not _hits(_advise(notes), "input_by_position")


# rule 5
def test_review_not_independent():
    def flow(value):
        return _flow(REVIEWED.replace("by: reviewer}", f"by: reviewer, independent: {value}}}"))
    roles = {"reviewer": {"write_policy": "no-edits"}}
    assert _hits(_advise(flow("false"), roles=roles), "review_not_independent") == {("f", "build")}
    assert not _hits(_advise(flow("true"), roles=roles), "review_not_independent")


# rule 6
def test_retry_keeps_edits():
    def flow(step_extra="", extra=""):
        return _flow(f"""
- {{id: build, role: coder, outputs: [patch]{step_extra}}}
- {{id: notes, role: w, write_policy: no-edits, inputs: [patch], outputs: [notes]}}
""", extra)
    assert _hits(_advise(flow(", retries: 2")), "retry_keeps_edits") == {("f", "build")}
    assert not _hits(_advise(flow(", retries: 2", "isolation: worktree")), "retry_keeps_edits")
    assert not _hits(_advise(flow(", retries: 2, write_policy: no-edits")), "retry_keeps_edits")
    assert not _hits(_advise(flow(", retries: 0")), "retry_keeps_edits")


# packaged flows
def _named_roles(flow):
    return {r for s in gy.effective_flow_steps(flow) for r in gy.step_roles(s)}


def test_packaged_flows():
    pairs = set()
    for name, flow in FLOWS.items():
        ext = _named_roles(flow)
        items = _advise(flow, external=ext, name=name)
        assert {i["code"] for i in items} <= {CODE["no_silence_limit"]}, name
        pairs |= {(i["flow"], i["step"]) for i in items}
        assert _advise(flow, external=ext, protections=True, name=name) == []
        assert _advise(flow, external=set(), name=name) == []
    assert pairs == EXPECTED_PACKAGED


EXPECTED_PACKAGED = {
    ("plan-only", "scout"), ("plan-only", "plan"),
    ("pair", "build"), ("pair", "review"),
    ("plan-build-review", "plan"), ("plan-build-review", "build"),
    ("plan-build-review", "review"),
    ("research", "research"),
    ("scout-plan-build-review", "scout"), ("scout-plan-build-review", "plan"),
    ("scout-plan-build-review", "build"), ("scout-plan-build-review", "review"),
    ("reviewed-plan", "scout"), ("reviewed-plan", "plan"), ("reviewed-plan", "review"),
    ("dual-review", "reviews"), ("dual-review", "merge"),
    ("team-build", "plan"), ("team-build", "build"), ("team-build", "audit"),
    ("team-build", "fix"), ("team-build", "review"),
    ("gated-build", "plan"), ("gated-build", "build"), ("gated-build", "review"),
    ("split-build-review", "build"), ("split-build-review", "review"),
    ("orchestrate", "solve"), ("orchestrate", "review"),
}


def test_advise_changes_nothing():
    rich = _flow("""
- {id: p1, role: p, write_policy: no-edits, outputs: [plan]}
- {id: p2, role: p, write_policy: no-edits, outputs: [plan]}
- {id: build, role: coder, outputs: [patch], review: {by: reviewer, independent: false}}
- {id: review, role: reviewer, inputs: [plan, {type: patch, from: build}], outputs: [review]}
""")
    roles = {"coder": {"harness": "x"}, "reviewer": {"write_policy": "no-edits"}}
    flows = [rich, *FLOWS.values()]
    for flow in flows:
        before, roles_before = copy.deepcopy(flow), copy.deepcopy(roles)
        digest = acceptance_records.digest(flow)
        _advise(flow, roles=roles, external=_named_roles(flow))
        assert flow == before and roles == roles_before
        assert acceptance_records.digest(flow) == digest


# printable / render
EVIL = "a\x1b[2J\r\n[error] forged\u202e\x9b\x7f\t"


def test_printable_and_render_are_one_safe_line():
    flow = {"steps": [{"id": EVIL, "role": "c", "outputs": ["patch"], "retries": 1},
                      {"id": "n", "role": "r", "write_policy": "no-edits", "inputs": ["patch"],
                       "outputs": ["notes"]}]}
    items = _advise(flow, name=EVIL)
    assert items
    for item in items:
        line = fa.render(item)
        assert all(0x20 <= ord(c) <= 0x7E for c in line)
        assert len(line.splitlines()) == 1 and line.startswith("[advice] flow ")
        assert len(line) <= fa.RENDER_LIMIT
        assert "\x1b" not in line and "\\x1b" in line
    out = fa.printable("x" * 1000, 50)
    assert len(out) == 50 and out.endswith("...")
    assert fa.printable("é\U0001f600") == "\\xe9\\U0001f600"


def test_render_format():
    item = {"code": "advice.x", "flow": "f", "step": "s", "detail": "D.", "fix": "F."}
    assert fa.render(item) == "[advice] flow f, step s: D. Fix: F. (advice.x)"


# protections_on
def test_protections_on(monkeypatch):
    monkeypatch.setitem(sys.modules, "garuda.flows.protections", None)
    assert fa.protections_on() is False
    fake = types.ModuleType("garuda.flows.protections")
    fake.enabled = lambda: True
    monkeypatch.setitem(sys.modules, "garuda.flows.protections", fake)
    monkeypatch.setattr("garuda.flows.protections", fake, raising=False)
    assert fa.protections_on() is True

    def boom():
        raise RuntimeError("no")
    fake.enabled = boom
    assert fa.protections_on() is False


def test_silence_fix_names_protections_only_when_the_setting_exists(monkeypatch):
    flow = _flow(WORK)
    monkeypatch.setattr(fa, "protections_available", lambda: False)
    (item,) = _advise(flow, external={"ext"})
    assert "protections" not in item["fix"] and item["fix"].endswith("on the step or the flow.")
    monkeypatch.setattr(fa, "protections_available", lambda: True)
    (item,) = _advise(flow, external={"ext"})
    assert "flows: {protections: true}" in item["fix"]


def test_protections_available_never_raises(monkeypatch):
    monkeypatch.setitem(sys.modules, "garuda.flows.protections", None)
    assert fa.protections_available() is False
