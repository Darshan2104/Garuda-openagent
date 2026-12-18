"""The flow failure matrix (#1209): helpers, shapes, six rule checkers and the known gaps.

A helper module (not collected). ``tests/test_flow_matrix.py`` runs each (shape, fault,
target) with the fake ACP agent (``--profile fault``, no model, no network) and checks six
rules against Garuda's own records -- the journal, receipts, step session metas, leases,
``git worktree list`` and the workspace files -- never printed messages or exception text.

Every role of a shape has its own runtime id and shim (``fake-<role>``), so a fault hits exactly
one role and the reviewer is never on the coder's runtime. A read-only (``no-edits``) step on an
external harness needs a confinement image: the ``fake_acp_confinement`` fixture simulates that
boundary, so the fake runs on the host in the workspace, which is what lets ``denied-action``
write where a real confined harness could not.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from garuda.acp.fake_agent import FAULT_KINDS
from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, infra_wait, packaged, signoff
from garuda.flows.engine import FlowRunner
from garuda.workspace.lease import LeaseStore
from tests.test_runtime_cli import _install_shim, _on_path, _pid_gone

REPO_ROOT = Path(__file__).resolve().parents[1]

#: The longest a flow run (or a resume) may take. A generous upper limit, never an expected
#: duration: a run is a few harness starts, each well under a second.
BOUND = 90.0
#: The bound of the silent harness with no limit: it never ends, so it only has to show that.
HANG_BOUND = 8.0
#: The silent fault's limits (whole minutes in ``garuda.yaml``; fractions are accepted).
SILENT_LIMITS = {"silence_min": 0.02, "tool_silence_min": 1}
IMAGE = "fake-acp-image"
#: How a trusted runtime entry classifies the fake's modes: ``garuda flow run`` (the CLI)
#: refuses a harness whose modes it cannot classify (``role.mode_unenforced``).
RUNTIME_MODES = "{ask: readonly, edit: smart, judge: auto, everything: yolo}"

FAULTS = FAULT_KINDS
PROTECTIONS_AVAILABLE = importlib.util.find_spec("garuda.flows.protections") is not None

#: Roles whose steps are read-only (``no-edits``), by role name.
READ_ONLY_ROLES = ("planner", "reviewer", "second-reviewer", "lead", "scout", "qa", "checker")
#: Roles a parallel group may hold (``permissions: readonly``).
READONLY_PERMISSION_ROLES = ("reviewer", "second-reviewer", "qa")


# --- shapes ----------------------------------------------------------------------------

def _roles_for(shape: "Shape") -> dict:
    roles = {}
    names, plain = shape.roles, shape.plain
    for name in names:
        spec: dict = {"harness": runtime_for(shape, name)}
        if name in READ_ONLY_ROLES and name not in plain:
            spec["write_policy"] = "no-edits"
        if name in READONLY_PERMISSION_ROLES:
            spec["permissions"] = "readonly"  # a parallel member must be a readonly role
        roles[name] = spec
    return roles


def runtime_of(role: str) -> str:
    return f"fake-{role}"


def runtime_for(shape: "Shape", role: str) -> str:
    return shape.runtime if role in shape.shared_roles else runtime_of(role)


def step_roles(step: dict) -> list[str]:
    """The roles one step runs: a role, a parallel group, or a delegate step's lead, worker
    and citer. A sign-off step runs none."""
    if "parallel" in step:
        return list(step["parallel"])
    if "delegate" in step:
        spec = step["delegate"]
        return [r for r in (spec["lead"], spec["worker"], spec.get("citer")) if r]
    return [step["role"]] if "role" in step else []


@dataclass(frozen=True)
class Shape:
    name: str
    steps: tuple
    #: The role(s) a fault can target, in the order the default set tries them.
    targets: tuple
    #: Extra top-level ``garuda.yaml`` keys (for example ``approvals``).
    config: dict = field(default_factory=dict)
    #: Extra text for the isolated global settings file.
    settings: str = ""
    #: The fake plays a delegate step's lead and workers (``--delegate``).
    delegate: bool = False
    #: Roles that are not read-only here although their name usually is (a delegate lead).
    plain: tuple = ()
    #: ``{target role: (helper role, fault)}``: the helper faults once so the target's step runs
    #: (a fix step only runs after the check before it failed).
    helpers: dict = field(default_factory=dict)
    #: The flow parks at a sign-off step; the driver answers it and resumes.
    signoff: bool = False
    #: The one runtime every role runs on, when a flow requires it (a delegate step runs only
    #: ``claude`` roles): one shim, so the fault names the block kind its target is asked for.
    runtime: str | None = None
    #: ``{target role: artifact block kind}`` the target is asked for, for a shared runtime.
    fault_for: dict = field(default_factory=dict)
    #: The role the interrupt fault lands on, when not the first target (a sign-off flow parks
    #: before its build, which a real run reaches only after a person answers).
    interrupt_target: str | None = None

    @property
    def shared_roles(self) -> list[str]:
        """The roles that run on the shape's one shared runtime: a delegate step's."""
        if not self.runtime:
            return []
        return [r for step in self.steps if "delegate" in step for r in step_roles(step)]

    @property
    def roles(self) -> list[str]:
        found: list[str] = []

        def add(role):
            if role not in found:
                found.append(role)

        for step in self.steps:
            for role in step_roles(step):
                add(role)
            if "review" in step:
                add(step["review"]["by"])
        return found

    def flow(self) -> dict:
        return {"steps": copy.deepcopy(list(self.steps))}

    @property
    def checkable(self) -> bool:
        """Whether a checked run (``flow run --check``) can be driven with the fake: no parallel
        group (refused), no delegate step (checked only with ``approvals.owned_delegate``), no
        sign-off step and no read-only step on an external harness (it runs in a container, and
        the simulated one has no worker tree the check can prove closed)."""
        roles = _roles_for(self)
        return not any("parallel" in step or "delegate" in step or "signoff" in step
                       or ("role" in step and read_only_step(step, roles))
                       for step in self.steps)


def _packaged(name: str) -> tuple:
    return tuple(copy.deepcopy(packaged.FLOWS[name]["steps"]))


SHAPES: dict[str, Shape] = {s.name: s for s in (
    Shape("one-step", ({"id": "work", "role": "coder", "outputs": ["patch"]},), ("coder",)),
    # A plain step that declares no outputs: nothing but the harness says when it is done.
    Shape("plain-step", ({"id": "work", "role": "coder"},), ("coder",)),
    Shape("plan-build", (
        {"id": "plan", "role": "planner", "write_policy": "no-edits", "outputs": ["plan"]},
        {"id": "build", "role": "coder", "inputs": ["plan"], "outputs": ["patch"]},
    ), ("coder", "planner")),
    # The packaged definitions, so the matrix stays in step with the product.
    Shape("reviewed-build", _packaged("plan-build-review"), ("coder",)),
    Shape("parallel-merge", _packaged("dual-review"), ("reviewer",)),
    # A lead delegates to workers (``tests/test_flow_delegate.py``, ``..._edit.py``); the fake
    # plays the lead (one task) and the workers (notes) under ``--delegate``.
    Shape("delegate-research", _packaged("research"), ("researcher", "lead"),
          delegate=True, plain=("lead",), runtime="claude",
          fault_for={"researcher": "notes", "lead": "tasks"}),
    Shape("delegate-edit", _packaged("split-build-review"), ("coder", "reviewer"),
          config={"approvals": {"parallel_edits": True}}, delegate=True, plain=("lead",),
          runtime="claude", fault_for={"coder": "notes", "reviewer": "review"}),
    # A failed check routes to a fix step and back (``tests/test_flow_branching.py``).
    Shape("branching-check", (
        {"id": "build", "role": "coder", "outputs": ["patch"]},
        {"id": "check", "role": "checker", "inputs": ["patch"], "outputs": ["notes"],
         "on_result": {"flow.step_failed": "fix"}, "max_hops": 2},
        {"id": "fix", "role": "fixer", "outputs": ["patch"], "on_result": {"done": "check"}},
    ), ("checker", "fixer"), settings="flows:\n  branching: true\n",
          helpers={"fixer": ("checker", "exit-mid-turn")}),
    # A step of hours (``tests/test_long_step.py``) with tiny limits: two turns a session.
    Shape("long-step", (
        {"id": "work", "role": "coder", "outputs": ["patch"],
         "long_run": {"max_hours": 1, "session_turns": 2}},
    ), ("coder",)),
    # A plan that waits for a person (``tests/test_flow_signoff.py``): the driver answers it.
    Shape("signoff", _packaged("gated-build"), ("coder", "planner"),
          config={"approvals": {"signoff_steps": True}}, signoff=True, interrupt_target="planner"),
    # The remaining packaged flows, so the matrix stays in step with the product.
    Shape("packaged-plan-only", _packaged("plan-only"), ("scout",)),
    Shape("packaged-pair", _packaged("pair"), ("reviewer",)),
    Shape("packaged-scout-plan-build-review", _packaged("scout-plan-build-review"), ("scout",)),
    Shape("packaged-reviewed-plan", _packaged("reviewed-plan"), ("planner",)),
    Shape("packaged-team-build", _packaged("team-build"), ("qa",)),
)}

#: Every packaged flow and the matrix shape that runs it.
PACKAGED_SHAPES: dict[str, str] = {
    "plan-only": "packaged-plan-only",
    "pair": "packaged-pair",
    "plan-build-review": "reviewed-build",
    "research": "delegate-research",
    "scout-plan-build-review": "packaged-scout-plan-build-review",
    "reviewed-plan": "packaged-reviewed-plan",
    "dual-review": "parallel-merge",
    "team-build": "packaged-team-build",
    "gated-build": "signoff",
    "split-build-review": "delegate-edit",
}
#: A packaged flow that cannot run on the fake agent, with the typed reason. Empty: all can.
PACKAGED_UNRUNNABLE: dict[str, str] = {}


def step_of(shape: Shape, role: str) -> dict:
    """The step a role's fault lands in (the first step that runs the role)."""
    for step in shape.steps:
        if role in step_roles(step):
            return step
    raise KeyError(role)


def read_only_step(step: dict, roles: dict) -> bool:
    if "delegate" in step:
        # A research step reads the web and writes notes; only ``mode: edit`` changes files.
        return step["delegate"].get("mode") != "edit"
    members = step_roles(step)
    return all("no-edits" in (step.get("write_policy"), roles[m].get("write_policy"))
               or roles[m].get("permissions") == "readonly" for m in members)


# --- the environment --------------------------------------------------------------------

@dataclass
class Env:
    tmp: Path
    repo: Path
    shape: Shape
    fault: str
    target: str
    roles: dict
    config: dict
    state_files: dict
    flow_session: str
    limits: dict | None
    store: SessionStore


def _git(path, *args):
    subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def make_repo(tmp: Path) -> Path:
    """A git repository with one commit (the ``repo`` fixture of ``tests/test_step_liveness.py``)."""
    path = tmp / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    (path / "a.txt").write_text("a\n")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


def build_env(tmp: Path, monkeypatch, shape_name: str, fault: str, target: str, *,
              protections: bool = False, fault_times: int = 1, limits: dict | None = None,
              infra_wait: bool | None = None, marker: Path | None = None,
              modes: bool = False) -> Env:
    """Shims, trusted settings and a garuda.yaml config for one run.

    The target role runs ``--profile fault`` (its state file counts the faults and logs each
    prompt's pid); every other role runs ``artifacts``. A shape's helper role faults once too, so
    the target's step runs. ``marker`` is touched when the target's shim starts.
    """
    shape = SHAPES[shape_name]
    assert target in shape.roles, (shape_name, target)
    repo = make_repo(tmp)
    bin_dir, state_dir = tmp / "bin", tmp / "state"
    bin_dir.mkdir()
    state_dir.mkdir()
    state_files = {}
    runtimes = []
    extra = ("--delegate", "--extra-modes", "default,acceptEdits", "--initial-mode",
             "acceptEdits", "--agent-info", '{"version": "0.110.1"}') if shape.delegate else ()
    helper = shape.helpers.get(target)
    shared = shape.shared_roles
    for role in shape.roles:
        rid = runtime_for(shape, role)
        if role in shared:
            if role != shared[0]:
                continue  # one shim for every delegate role; the fault names the block asked for
            if target in shared:
                state_files[target] = state_dir / f"{target}.json"
                made = _install_shim(tmp / "shims" / role, "fault", marker=marker,
                                     state_file=state_files[target],
                                     extra=("--fault", fault, "--fault-times", str(fault_times),
                                            "--fault-for", shape.fault_for[target], *extra))
            else:
                made = _install_shim(tmp / "shims" / role, "artifacts", extra=extra)
        elif role == target:
            state_files[role] = state_dir / f"{role}.json"
            made = _install_shim(tmp / "shims" / role, "fault", state_file=state_files[role],
                                 marker=marker,
                                 extra=("--fault", fault, "--fault-times", str(fault_times)))
        elif helper and role == helper[0]:  # its log is not the target's: rules read the target's
            made = _install_shim(tmp / "shims" / role, "fault",
                                 state_file=state_dir / f"{role}-helper.json",
                                 extra=("--fault", helper[1], "--fault-times", "1"))
        else:
            made = _install_shim(tmp / "shims" / role, "artifacts")
        os.replace(made, bin_dir / rid)
        runtimes.append(f"  - runtime_id: {rid}\n    kind: acp\n    command: [{rid}]\n"
                        f"    version: '{'0.110.1' if rid == shape.runtime else '1'}'\n"
                        "    setup: Install the fake shim.\n"
                        + (f"    modes: {RUNTIME_MODES}\n" if modes else ""))
    settings = tmp / "trusted-settings.yaml"
    body = "runtimes:\n" + "".join(runtimes)
    if protections:
        body += "flows:\n  protections: true\n"
        assert "flows:" not in shape.settings, "merge the flows keys of the shape and protections"
    body += shape.settings
    settings.write_text(body, encoding="utf-8")
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    _on_path(monkeypatch, bin_dir)
    roles = _roles_for(shape)
    harnesses = {runtime_for(shape, role):
                 {"confinement": {"image": IMAGE, "command": [runtime_for(shape, role)]}}
                 for role in shape.roles if role in READ_ONLY_ROLES and role not in shape.plain}
    flow = shape.flow()
    if infra_wait is None:
        # The fault the wait exists for; not with a helper fault, which the wait would absorb
        # (the check would not fail, and the fix step would never run).
        infra_wait = fault == "connection-drop" and not helper
    if infra_wait:
        flow["infra_wait"] = True
    config = {"version": 1, "roles": roles, "harnesses": harnesses, "flows": {shape_name: flow},
              **copy.deepcopy(shape.config)}
    if fault == "silent" and limits is None:
        limits = SILENT_LIMITS  # ``limits={}`` is the silent harness with no limit at all
    return Env(tmp=tmp, repo=repo, shape=shape, fault=fault, target=target, roles=roles,
               config=config, state_files=state_files, flow_session=str(uuid.uuid4()),
               limits=limits, store=SessionStore())


def shorten_waits(monkeypatch) -> list[float]:
    """``infra_wait``'s clock and sleep, shortened as ``tests/test_flow_infra_wait.py``'s
    ``clock`` fixture does: a sleep only advances the clock (and yields once)."""
    now = [1_000_000.0]
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(infra_wait, "_clock", lambda: now[0])
    monkeypatch.setattr(infra_wait, "_sleep", sleep)
    return sleeps


def runner_for(env: Env, **kw) -> FlowRunner:
    from garuda.flows.launch import launch_step

    resolved = gy.resolve(gy.parse(env.config), None)
    flow = json.loads(json.dumps(resolved.config["flows"][env.shape.name]))
    if env.limits:
        flow["limits"] = env.limits
    return FlowRunner(env.store, env.repo, env.shape.name, flow, resolved, task="t",
                      launcher=launch_step, flow_session=env.flow_session, **kw)


# --- driving a flow -----------------------------------------------------------------------

@dataclass
class Outcome:
    """One bounded run: what came back, never why (rules read the records, not messages)."""
    timed_out: bool = False
    stop_code: str | None = None      # a FlowStopped the run returned or raised
    untyped: str | None = None        # the class name of any other exception
    completed: bool = False
    journal_len: int = 0
    done_steps: tuple = ()            # steps with a ``done`` receipt when the run began


async def run_bounded(env: Env, *, resume: bool = False, bound: float = BOUND) -> Outcome:
    """Run (or resume) the flow in-process under ``asyncio.wait_for(..., bound)``."""
    from garuda.flows.engine import FlowStopped

    out = Outcome(journal_len=len(engine.journal(env.store, env.flow_session)),
                  done_steps=tuple(sorted({r["step"] for r in engine.receipts(
                      env.store, env.flow_session) if r.get("status") == "done"})))
    try:
        result = await asyncio.wait_for(runner_for(env).run(resume=resume), bound)
    except asyncio.TimeoutError:
        out.timed_out = True
    except FlowStopped as exc:
        out.stop_code = exc.code
    except Exception as exc:  # noqa: BLE001 - recorded by class only; rules read records
        out.untyped = type(exc).__name__
    else:
        out.completed = result.completed
        out.stop_code = None if result.stopped is None else result.stopped.code
    return out


# --- records ---------------------------------------------------------------------------------

@dataclass
class Records:
    env: Env
    store: SessionStore
    repo: Path
    before: dict
    first: Outcome
    resume: Outcome | None = None
    #: Resumes after the first (a sign-off: the flow parks again after a resume, then continues).
    later: list = field(default_factory=list)
    resume_ran: bool = False
    killed: list = field(default_factory=list)

    @property
    def flow_session(self) -> str:
        return self.env.flow_session


def fingerprint(repo: Path) -> dict:
    """Paths and content hashes of every non-ignored file outside ``.git``, plus HEAD."""
    listed = subprocess.run(["git", "-C", str(repo), "ls-files", "-co", "--exclude-standard", "-z"],
                            check=True, capture_output=True).stdout.split(b"\0")
    files = {}
    for raw in filter(None, listed):
        path = repo / raw.decode()
        if path.is_file():
            files[raw.decode()] = hashlib.sha256(path.read_bytes()).hexdigest()
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True,
                          capture_output=True, text=True).stdout.strip()
    return {"head": head, "files": files}


def flow_meta(records: Records) -> dict:
    try:
        return records.store.load_meta(records.flow_session)
    except Exception:  # noqa: BLE001 - no flow session record at all
        return {}


def harness_pids(records: Records) -> set[int]:
    """Every harness pid Garuda or the fake recorded: step metas' ``runtime_children`` and the
    fake's state-file pid log."""
    pids: set[int] = set()
    for row in records.store.list_sessions(None):
        sid = row.get("session_id")
        if not isinstance(sid, str):
            continue
        meta = records.store.load_meta(sid)
        for child in meta.get("runtime_children", []) or []:
            if type(child.get("pid")) is int:
                pids.add(child["pid"])
    for path in records.env.state_files.values():
        pids |= {e["pid"] for e in fault_log(path) if type(e.get("pid")) is int}
    return pids


def fault_log(path: Path) -> list[dict]:
    try:
        return json.loads(Path(path).read_text()).get("log", [])
    except (OSError, ValueError):
        return []


def kill_pids(pids) -> list[int]:
    killed = []
    for pid in pids:
        if not _pid_gone(pid):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
            killed.append(pid)
    return killed


# --- known stop codes -------------------------------------------------------------------------

_ROW = re.compile(r"^\|\s*`([a-z_]+\.[a-z_.]+)`\s*\|(.*)\|\s*$")


def documented_codes() -> dict[str, str]:
    """``{code: what to do}`` from the troubleshooting tables (rows with a non-empty cell)."""
    codes = {}
    text = (REPO_ROOT / "docs" / "reference" / "troubleshooting.md").read_text(encoding="utf-8")
    for line in text.splitlines():
        match = _ROW.match(line)
        if match:
            cells = match.group(2).rsplit("|", 1)
            todo = cells[-1].strip() if len(cells) > 1 else ""
            if todo:
                codes[match.group(1)] = todo
    return codes


def engine_stop_codes() -> set[str]:
    found = set()
    for name, value in vars(engine).items():
        if isinstance(value, str) and re.fullmatch(r"(flow|workspace|role|harness)\.[a-z_]+", value) \
                and name.endswith(("_STOP", "_STOPS")):
            found.add(value)
    found |= set(engine.RESUMABLE_CHECKED_STOPS) | set(engine.QUARANTINE_STOPS)
    return found


def known_stop(code) -> bool:
    """A typed stop code with a next step: documented with a "What to do", or a resumable stop."""
    if not isinstance(code, str):
        return False
    return code in documented_codes() or code in engine.RESUMABLE_CHECKED_STOPS


# --- the six rule checkers --------------------------------------------------------------------

def _declared_outputs(records: Records, step_id: str) -> list[str]:
    for step in records.env.shape.steps:
        if step["id"] == step_id:
            return list(step.get("outputs", []))
    return []


def check_rule1(records: Records) -> list[str]:
    """Rule 1, bounded end: the run came back within the bound, completed or stopped with a
    typed code and a next step."""
    out = []
    if records.first.timed_out:
        return ["rule 1: the run did not return within its bound"]
    if records.first.untyped:
        out.append("rule 1: the run raised an untyped exception")
    meta = flow_meta(records)
    state = meta.get("flow_state")
    if state == "completed":
        return out
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if state in ("stopped", "quarantined") and known_stop(stop.get("code")):
        return out
    out.append(f"rule 1: flow_state {state!r} with stop code {stop.get('code')!r} is neither "
               "completed nor a typed stop with a next step")
    return out


def _step_sessions(records: Records) -> dict[str, tuple[str, int]]:
    """``{step session id: (step, attempt)}`` from the receipts."""
    found = {}
    for receipt in engine.receipts(records.store, records.flow_session):
        sid = receipt.get("session_id")
        if isinstance(sid, str):
            found[sid] = (receipt["step"], receipt["attempt"])
        for member in receipt.get("members", []) or []:
            if isinstance(member, dict) and isinstance(member.get("session_id"), str):
                found[member["session_id"]] = (receipt["step"], receipt["attempt"])
    return found


def _session_pids(records: Records, sid: str) -> set[int]:
    meta = records.store.load_meta(sid)
    return {c["pid"] for c in meta.get("runtime_children", []) or [] if type(c.get("pid")) is int}


def faulted_attempts(records: Records) -> set[tuple[str, int]]:
    """(step, attempt) whose harness turn faulted, from the fake's pid log and the step metas."""
    faulted_pids = set()
    for path in records.env.state_files.values():
        faulted_pids |= {e["pid"] for e in fault_log(path) if e.get("faulted")}
    return {key for sid, key in _step_sessions(records).items()
            if _session_pids(records, sid) & faulted_pids}


def check_rule2(records: Records) -> list[str]:
    """Rule 2, never done on failure: no ``done`` receipt for an attempt whose turn faulted,
    unless a later turn of the same attempt (a repair or continuation) produced every declared
    output; a step with no declared outputs, done after only a cut-off or refused turn, is one."""
    out = []
    faulted = faulted_attempts(records)
    for receipt in engine.receipts(records.store, records.flow_session):
        key = (receipt["step"], receipt["attempt"])
        if receipt.get("status") != "done" or key not in faulted:
            continue
        declared = _declared_outputs(records, receipt["step"])
        have = {o.get("type") for o in (receipt.get("outputs") or []) if isinstance(o, dict)}
        # Every session of the attempt: a delegate step's lead repairs in a session of its own.
        # The shared shim of a delegate shape logs only prompts of the target's block kind, so a
        # later answered turn of another role cannot stand in for the target's.
        pids = set().union(*(_session_pids(records, sid)
                             for sid, k in _step_sessions(records).items() if k == key))
        turns = [e for p in records.env.state_files.values() for e in fault_log(p)
                 if e.get("pid") in pids]
        later_turn = any(not e.get("faulted") for e in turns)
        if declared and not set(declared) <= have:
            out.append(f"rule 2: {key} is done after a faulted turn but lacks "
                       f"{sorted(set(declared) - have)}")
        elif declared and records.env.fault != "denied-action" and not later_turn:
            out.append(f"rule 2: {key} is done with every output but no turn after the "
                       "faulted one")
        elif not declared and records.env.fault in ("cut-off", "refusal") and not later_turn:
            out.append(f"rule 2: {key} has no declared outputs and is done after a "
                       f"{records.env.fault} turn")
    return out


def _session_of(records: Records, key) -> str:
    for sid, found in _step_sessions(records).items():
        if found == key:
            return sid
    return ""


def check_rule3(records: Records) -> list[str]:
    """Rule 3, attempt bookkeeping."""
    out = []
    events = engine.journal(records.store, records.flow_session)
    intents: dict[tuple, int] = {}
    seen_receipt: set[tuple] = set()
    for event in events:
        if not isinstance(event.get("step"), str) or type(event.get("attempt")) is not int:
            continue
        key = (event["step"], event["attempt"])
        if event.get("event") == "intent":
            intents[key] = intents.get(key, 0) + 1
            if event["attempt"] > 1 and (event["step"], event["attempt"] - 1) not in seen_receipt:
                out.append(f"rule 3: intent for {key} before the receipt of attempt "
                           f"{event['attempt'] - 1}")
        elif event.get("event") == "receipt":
            if key in seen_receipt:
                out.append(f"rule 3: a second receipt event for {key}")
            seen_receipt.add(key)
    for key, count in intents.items():
        if count != 1:
            out.append(f"rule 3: {count} intents for {key}")
    receipts_on_disk = [(r["step"], r["attempt"]) for r in
                        engine.receipts(records.store, records.flow_session)]
    for key in set(receipts_on_disk):
        if receipts_on_disk.count(key) > 1:
            out.append(f"rule 3: {receipts_on_disk.count(key)} receipts for {key}")
    state = flow_meta(records).get("flow_state")
    unsettled = engine.unsettled_attempts(records.store, records.flow_session)
    if unsettled and state != "quarantined":
        out.append(f"rule 3: unsettled attempts {unsettled} in a {state!r} flow")
    return out


def check_rule4(records: Records) -> list[str]:
    """Rule 4, resume: a stopped flow resumes to completion with no new intent for a step that
    was already done, or stops or refuses with a typed code."""
    first = records.first
    if first.timed_out or first.completed:
        return []
    out = []
    if records.resume is None:
        return ["rule 4: a stopped flow was not resumed"]
    events = engine.journal(records.store, records.flow_session)
    for resumed in [records.resume, *records.later]:
        if resumed.timed_out:
            return out + ["rule 4: the resume did not return within its bound"]
        if resumed.untyped:
            out.append("rule 4: the resume raised an untyped exception")
        if not resumed.completed and not known_stop(resumed.stop_code):
            out.append(f"rule 4: the resume ended with {resumed.stop_code!r}, not a typed stop")
        for event in events[resumed.journal_len:]:
            if event.get("event") == "intent" and event.get("step") in resumed.done_steps:
                out.append(f"rule 4: the resume started step {event['step']!r} again after it "
                           "was done")
    return out


def check_rule5(records: Records) -> list[str]:
    """Rule 5, nothing left behind: harness pids gone, no lease holder, one git worktree, no
    recorded step copy."""
    out = []
    alive = sorted(pid for pid in harness_pids(records) if not _pid_gone(pid))
    if alive:
        out.append(f"rule 5: harness pids still alive: {alive}")
    holders = LeaseStore().holders_of(records.repo)
    if holders:
        out.append(f"rule 5: workspace lease holders left: {len(holders)}")
    listing = subprocess.run(["git", "-C", str(records.repo), "worktree", "list", "--porcelain"],
                             capture_output=True, text=True).stdout
    worktrees = [line for line in listing.splitlines() if line.startswith("worktree ")]
    if len(worktrees) != 1:
        out.append(f"rule 5: {len(worktrees)} git worktrees")
    for path in _recorded_copies(records):
        if Path(path).exists():
            out.append(f"rule 5: step copy still exists: {path}")
    return out


def _recorded_copies(records: Records) -> list[str]:
    """Absolute paths in the flow meta that name a step copy (a snapshot, copy or scratch)."""
    found: list[str] = []

    def walk(key, value):
        if isinstance(value, dict):
            for k, v in value.items():
                walk(str(k), v)
        elif isinstance(value, list):
            for v in value:
                walk(key, v)
        elif isinstance(value, str) and os.path.isabs(value):
            if re.search(r"copy|snapshot|scratch", key) or "/snapshots/" in value:
                found.append(value)

    walk("", flow_meta(records))
    return found


def _caught_stray_write(records: Records, after: dict) -> bool:
    """The fault's own write from a read-only step that the flow caught (#1217).

    Garuda never reverts a user's files, so a write it could not prevent (the simulated
    boundary lets the fake write) stays in the workspace. It breaks no rule only while the flow
    is still stopped on it: the only change is ``sneaky.txt``, HEAD has not moved, the flow is
    stopped with ``flow.no_edits_changed`` and the step that wrote it was never recorded done.
    A resume that accepted the file (the bug) completes the flow, so it still breaks."""
    if records.env.fault != "denied-action" or after["head"] != records.before["head"]:
        return False
    differing = {path for path, _ in
                 set(after["files"].items()) ^ set(records.before["files"].items())}
    meta = flow_meta(records)
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if (differing != {"sneaky.txt"} or meta.get("flow_state") != "stopped"
            or stop.get("code") != "flow.no_edits_changed"):
        return False
    target = step_of(records.env.shape, records.env.target)
    return not any(r.get("step") == target["id"] and r.get("status") == "done"
                   for r in engine.receipts(records.store, records.flow_session))


def check_rule6(records: Records) -> list[str]:
    """Rule 6, read-only steps changed nothing."""
    out = []
    after = fingerprint(records.repo)
    roles = records.env.roles
    steps = records.env.shape.steps
    if all(read_only_step(step, roles) for step in steps):
        if after != records.before and not _caught_stray_write(records, after):
            changed = sorted(set(after["files"].items()) ^ set(records.before["files"].items()))
            out.append(f"rule 6: a flow of read-only steps changed the workspace "
                       f"({len(changed)} file entries, head {'same' if after['head'] == records.before['head'] else 'moved'})")
        return out
    # A fault that writes (``denied-action``) writes from the step it targets: if that step is
    # read-only, its file must not be in the final workspace while the step is recorded done.
    target_step = step_of(records.env.shape, records.env.target)
    if records.env.fault == "denied-action" and read_only_step(target_step, roles) \
            and (records.repo / "sneaky.txt").exists():
        done = [r for r in engine.receipts(records.store, records.flow_session)
                if r.get("step") == target_step["id"] and r.get("status") == "done"]
        if done:
            out.append(f"rule 6: sneaky.txt written from read-only step {target_step['id']!r} "
                       "is in the workspace while its receipt says done")
    return out


CHECKS = (check_rule1, check_rule2, check_rule3, check_rule4, check_rule5, check_rule6)


def check_all(records: Records) -> list[str]:
    return [v for check in CHECKS for v in check(records)]


class RuleBroken(Exception):
    """A known gap's own rule broke: the only failure its strict xfail accepts."""


def assert_rules(records: Records, pair: tuple[str, str, str]) -> None:
    """Every rule holds; for a known gap, only the gap's own rule may break (raised as
    ``RuleBroken``), so a gap cannot hide a second broken rule behind its expected failure."""
    violations = check_all(records)
    gap = KNOWN_GAPS.get(pair)
    if gap is None:
        assert violations == []
        return
    other = [v for v in violations if not v.startswith(gap[0] + ":")]
    assert other == [], f"known gap {pair} ({gap[0]}) also breaks: {other}"
    if violations:
        raise RuleBroken(violations)


# --- the whole pair ------------------------------------------------------------------------------

def answer_signoff(env: Env) -> None:
    """Approve the pending sign-off as a person would (``garuda.flows.signoff.answer``)."""
    signoff.answer(env.store, env.flow_session, env.store.load_meta(env.flow_session),
                   approve=True, by="matrix")


async def run_pair(env: Env, *, bound: float = BOUND) -> Records:
    """Run the flow, resume it if it stopped, and gather the records. A flow that parks at a
    sign-off is answered (approved) and resumed again."""
    before = fingerprint(env.repo)
    first = await run_bounded(env, bound=bound)
    records = Records(env=env, store=env.store, repo=env.repo, before=before, first=first)
    if first.timed_out:
        # Cancel (wait_for already did), then kill every harness pid we can find.
        records.killed = kill_pids(harness_pids(records))
        return records
    last = first
    for _ in range(4):
        if last.completed:
            break
        if env.shape.signoff and last.stop_code == signoff.WAIT_STOP:
            answer_signoff(env)
        last = await run_bounded(env, resume=True, bound=bound)
        records.resume_ran = True
        if records.resume is None:
            records.resume = last
        else:
            records.later.append(last)
        if last.timed_out:
            records.killed = kill_pids(harness_pids(records))
            break
        if not (env.shape.signoff and last.stop_code == signoff.WAIT_STOP):
            break
    return records


# --- the interrupt fault: SIGTERM to a real ``garuda flow run`` ----------------------------------

INTERRUPT = "interrupt"
#: How long the subprocess may take to reach its target's prompt, and to end after SIGTERM.
REACH_BOUND = 60.0
EXIT_BOUND = 120.0

#: ``garuda flow run`` with the ``fake_acp_confinement`` fixture's simulated Docker boundary
#: (a monkeypatch cannot cross into a subprocess, so the same patches are applied here).
BOOTSTRAP = """
import sys
sys.argv = ["garuda", *sys.argv[1:]]
from garuda.acp import catalog
from garuda.workspace import confined_acp as ca
which = ca.shutil.which
make_adapter = catalog.adapter_for_manifest
checked = {}
def preflight(workspace, confinement):
    checked[workspace] = confinement
def adapter(manifest, *, argv_override=None, cwd=None, **kwargs):
    if argv_override is None:
        return make_adapter(manifest, cwd=cwd, **kwargs)
    mount = next(arg for arg in argv_override if arg.endswith(f":{cwd}:ro"))
    workspace = mount.removesuffix(f":{cwd}:ro")
    image = checked[workspace].image
    command = argv_override[argv_override.index(image) + 1:]
    return make_adapter(manifest, argv_override=command, cwd=workspace, **kwargs)
ca.shutil.which = lambda cmd: "/fake/docker" if cmd == "docker" else which(cmd)
ca.preflight = preflight
catalog.adapter_for_manifest = adapter
from garuda.interfaces.main import main
main()
"""


def interrupt_env(tmp: Path, monkeypatch, shape: str, target: str) -> Env:
    """An environment whose target role is mid-turn forever (the ``silent`` fault, no limit) and
    touches a marker file when its shim starts."""
    env = build_env(tmp, monkeypatch, shape, "silent", target, fault_times=1000, limits={},
                    marker=tmp / "target-started", modes=True)
    gy.user_path().write_text(gy.dump(env.config))  # the subprocess reads the user layer
    return env


def _flow_outcome(env: Env) -> Outcome:
    """What the interrupted run left, read from the flow's own record."""
    flows = [row["session_id"] for row in env.store.list_sessions(None)
             if row.get("kind") == "flow"]
    if len(flows) != 1:
        return Outcome(untyped=f"{len(flows)} flow sessions")
    env.flow_session = flows[0]
    meta = flow_meta(Records(env=env, store=env.store, repo=env.repo, before={},
                             first=Outcome()))
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    return Outcome(completed=meta.get("flow_state") == "completed", stop_code=stop.get("code"))


def run_interrupted(env: Env, checked: bool | None = None) -> tuple[Outcome, bool]:
    """Start ``garuda flow run`` as a subprocess, SIGTERM it once the target's prompt is in
    flight, wait (bounded) for it to end, and read the outcome. ``(outcome, reached)``: whether
    the target's turn was reached before the flow ended by itself. The subprocess never outlives
    this call. A checked run (``--check true``, the route that settles an interrupted attempt)
    is the default where the flow can be checked."""
    if checked is None:
        checked = env.shape.checkable
    log = env.tmp / "flow-run.log"  # for a failure's diagnosis only; no rule reads it
    proc = subprocess.Popen(
        [sys.executable, "-c", BOOTSTRAP, "flow", "run", env.shape.name, "-t", "t",
         "--workspace", str(env.repo), *(["--check", "true"] if checked else [])],
        cwd=str(env.repo), env=dict(os.environ, PYTHONPATH=str(REPO_ROOT)),
        stdin=subprocess.DEVNULL, stdout=log.open("wb"), stderr=subprocess.STDOUT,
        start_new_session=True)
    marker, state = env.tmp / "target-started", env.state_files[env.target]
    reached = timed_out = False
    try:
        deadline = time.monotonic() + REACH_BOUND
        while proc.poll() is None and time.monotonic() < deadline:
            if marker.exists() and fault_log(state):  # started, and its prompt is in flight
                reached = True
                break
            time.sleep(0.1)
        if reached:
            proc.send_signal(signal.SIGTERM)
        try:
            proc.wait(timeout=EXIT_BOUND)
        except subprocess.TimeoutExpired:
            timed_out = True
    finally:
        if proc.poll() is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    outcome = _flow_outcome(env)
    outcome.timed_out = timed_out
    return outcome, reached


def switch_fault_off(env: Env) -> None:
    """Later prompts of the target answer: its fault count is used up (the fake's state file)."""
    path = env.state_files[env.target]
    state = json.loads(path.read_text())
    path.write_text(json.dumps({**state, "fault_prompts": 10 ** 9}))


async def run_interrupt_pair(env: Env, *, bound: float = BOUND) -> tuple[Records, bool]:
    """SIGTERM a real flow run, then resume it in-process (bounded)."""
    before = fingerprint(env.repo)
    first, reached = await asyncio.to_thread(run_interrupted, env)
    records = Records(env=env, store=env.store, repo=env.repo, before=before, first=first)
    if first.timed_out or not reached or first.completed or not env.flow_session:
        records.killed = kill_pids(harness_pids(records))
        return records, reached
    switch_fault_off(env)
    records.resume_ran = True
    records.resume = await run_bounded(env, resume=True, bound=bound)
    if records.resume.timed_out:
        records.killed = kill_pids(harness_pids(records))
    return records, reached


# --- known gaps and the pairs -----------------------------------------------------------------------

_UNCHECKED_KILL = ("an unchecked flow ended by SIGTERM stays 'interrupted' with an intent and "
                   "no receipt; resume quarantines it and the flow records no stop code")
#: A (shape, fault, target) that breaks a rule on main: ``("rule N", "#issue", "why")``.
KNOWN_GAPS: dict[tuple[str, str, str], tuple[str, str, str]] = {
    ("plain-step", "cut-off", "coder"): (
        "rule 2", "#1205",
        "a step with no declared outputs whose only turn ended max_tokens is recorded done"),
    ("plain-step", "refusal", "coder"): (
        "rule 2", "#1216",
        "a step with no declared outputs whose only turn ended refusal is recorded done"),
    ("plan-build", "interrupt", "coder"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("reviewed-build", "interrupt", "coder"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("parallel-merge", "interrupt", "reviewer"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("delegate-research", "interrupt", "researcher"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("delegate-edit", "interrupt", "coder"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("branching-check", "interrupt", "checker"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("signoff", "interrupt", "planner"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("packaged-plan-only", "interrupt", "scout"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("packaged-pair", "interrupt", "reviewer"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("packaged-scout-plan-build-review", "interrupt", "scout"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("packaged-reviewed-plan", "interrupt", "planner"): ("rule 1", "#1218", _UNCHECKED_KILL),
    ("packaged-team-build", "interrupt", "qa"): ("rule 1", "#1218", _UNCHECKED_KILL),
}

#: The default set: every fault at least once, every shape at least once.
DEFAULT_PAIRS: list[tuple[str, str, str]] = [
    ("one-step", "silent", "coder"),
    ("one-step", "exit-mid-turn", "coder"),
    ("one-step", "connection-drop", "coder"),
    ("one-step", "cut-off", "coder"),
    ("one-step", "too-large", "coder"),
    ("one-step", "refusal", "coder"),
    ("one-step", "usage-limit", "coder"),
    ("plain-step", "cut-off", "coder"),
    ("plain-step", "refusal", "coder"),
    ("plan-build", "denied-action", "planner"),
    ("plan-build", "malformed", "coder"),
    ("plan-build", "refusal", "planner"),
    ("plan-build", "exit-mid-turn", "planner"),
    ("reviewed-build", "cut-off", "coder"),
    ("reviewed-build", "missing", "coder"),
    ("reviewed-build", "denied-action", "coder"),
    ("parallel-merge", "denied-action", "reviewer"),
    ("parallel-merge", "malformed", "reviewer"),
    ("parallel-merge", "connection-drop", "reviewer"),
    ("delegate-research", "cut-off", "researcher"),
    ("delegate-edit", "cut-off", "coder"),
    ("branching-check", "refusal", "checker"),
    ("long-step", "cut-off", "coder"),
    ("signoff", "exit-mid-turn", "planner"),
    ("packaged-plan-only", "missing", "scout"),
    ("packaged-pair", "cut-off", "reviewer"),
    ("packaged-scout-plan-build-review", "cut-off", "scout"),
    ("packaged-reviewed-plan", "malformed", "planner"),
    ("packaged-team-build", "refusal", "qa"),
]
#: With ``flows.protections`` on (once it exists): a small subset.
PROTECTIONS_ON_PAIRS: list[tuple[str, str, str]] = [
    ("one-step", "cut-off", "coder"),
    ("plan-build", "exit-mid-turn", "planner"),
    ("parallel-merge", "denied-action", "reviewer"),
]


def full_pairs() -> list[tuple[str, str, str]]:
    return [(s.name, f, t) for s in SHAPES.values() for f in FAULTS for t in s.targets]


#: The interrupt fault (SIGTERM to a real subprocess) runs against each shape's first target:
#: one pair in the default set, the rest in the full matrix.
DEFAULT_INTERRUPT_PAIRS = [("one-step", INTERRUPT, "coder")]


def interrupt_pairs() -> list[tuple[str, str, str]]:
    return [(s.name, INTERRUPT, s.interrupt_target or s.targets[0]) for s in SHAPES.values()]


def interrupt_params() -> list:
    marks = [pytest.mark.skipif(sys.platform != "linux",
                                reason="an interrupted flow run is checked on Linux only")]
    params = []
    for pair in interrupt_pairs():
        full = pair not in DEFAULT_INTERRUPT_PAIRS
        param = pair_param(pair, full=full)
        params.append(pytest.param(*param.values[:3], marks=[*param.marks, *marks], id=param.id))
    return params


def pair_param(pair, *, protections: str = "off", full: bool = False):
    """A ``pytest.param`` for one pair: strict xfail when it is a known gap."""
    marks = []
    if full:
        marks += [pytest.mark.flow_matrix_full,
                  pytest.mark.skipif(os.environ.get("GARUDA_FLOW_MATRIX") != "full",
                                     reason="the full matrix runs with GARUDA_FLOW_MATRIX=full")]
    if protections == "on":
        marks.append(pytest.mark.skipif(
            not PROTECTIONS_AVAILABLE,
            reason="garuda.flows.protections does not exist on this branch"))
    gap = KNOWN_GAPS.get(pair)
    if gap:
        rule, issue, why = gap
        marks.append(pytest.mark.xfail(strict=True, raises=RuleBroken,
                                       reason=f"{issue}: {rule}: {why}"))
    return pytest.param(*pair, protections, marks=marks,
                        id="-".join((*pair, protections)) if protections == "on"
                        or pair[1] != INTERRUPT else "-".join(pair))


def all_params() -> list:
    """The default set, the protections-on subset, then the rest of the full product."""
    params = [pair_param(p) for p in DEFAULT_PAIRS]
    params += [pair_param(p, protections="on") for p in PROTECTIONS_ON_PAIRS]
    params += [pair_param(p, full=True) for p in full_pairs() if p not in DEFAULT_PAIRS]
    return params
