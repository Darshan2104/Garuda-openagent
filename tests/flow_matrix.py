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
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from garuda.acp.fake_agent import FAULT_KINDS
from garuda.config import garuda_yaml as gy
from garuda.core.sessions import SessionStore
from garuda.flows import engine, infra_wait, packaged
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

FAULTS = FAULT_KINDS
PROTECTIONS_AVAILABLE = importlib.util.find_spec("garuda.flows.protections") is not None

#: Roles whose steps are read-only (``no-edits``), by role name.
READ_ONLY_ROLES = ("planner", "reviewer", "second-reviewer", "lead")


# --- shapes ----------------------------------------------------------------------------

def _roles_for(names) -> dict:
    roles = {}
    for name in names:
        spec: dict = {"harness": runtime_of(name)}
        if name in READ_ONLY_ROLES:
            spec["write_policy"] = "no-edits"
        if name in ("reviewer", "second-reviewer"):
            spec["permissions"] = "readonly"  # a parallel member must be a readonly role
        roles[name] = spec
    return roles


def runtime_of(role: str) -> str:
    return f"fake-{role}"


@dataclass(frozen=True)
class Shape:
    name: str
    steps: tuple
    #: The role(s) a fault can target, in the order the default set tries them.
    targets: tuple

    @property
    def roles(self) -> list[str]:
        found: list[str] = []

        def add(role):
            if role not in found:
                found.append(role)

        for step in self.steps:
            for role in step.get("parallel", [step.get("role")]):
                add(role)
            if "review" in step:
                add(step["review"]["by"])
        return found

    def flow(self) -> dict:
        return {"steps": copy.deepcopy(list(self.steps))}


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
)}


def step_of(shape: Shape, role: str) -> dict:
    """The step a role's fault lands in (the first step that runs the role)."""
    for step in shape.steps:
        if role in step.get("parallel", [step.get("role")]):
            return step
    raise KeyError(role)


def read_only_step(step: dict, roles: dict) -> bool:
    members = step.get("parallel", [step.get("role")])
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
              infra_wait: bool | None = None) -> Env:
    """Shims, trusted settings and a garuda.yaml config for one run.

    The target role runs ``--profile fault`` (its state file counts the faults and logs each
    prompt's pid); every other role runs ``artifacts``.
    """
    shape = SHAPES[shape_name]
    assert target in shape.roles, (shape_name, target)
    repo = make_repo(tmp)
    bin_dir, state_dir = tmp / "bin", tmp / "state"
    bin_dir.mkdir()
    state_dir.mkdir()
    state_files = {}
    runtimes = []
    for role in shape.roles:
        rid = runtime_of(role)
        if role == target:
            state_files[role] = state_dir / f"{role}.json"
            made = _install_shim(tmp / "shims" / role, "fault", state_file=state_files[role],
                                 extra=("--fault", fault, "--fault-times", str(fault_times)))
        else:
            made = _install_shim(tmp / "shims" / role, "artifacts")
        os.replace(made, bin_dir / rid)
        runtimes.append(f"  - runtime_id: {rid}\n    kind: acp\n    command: [{rid}]\n"
                        "    version: '1'\n    setup: Install the fake shim.\n")
    settings = tmp / "trusted-settings.yaml"
    body = "runtimes:\n" + "".join(runtimes)
    if protections:
        body += "flows:\n  protections: true\n"
    settings.write_text(body, encoding="utf-8")
    monkeypatch.setenv("GARUDA_GLOBAL_SETTINGS", str(settings))
    _on_path(monkeypatch, bin_dir)
    roles = _roles_for(shape.roles)
    harnesses = {runtime_of(role): {"confinement": {"image": IMAGE, "command": [runtime_of(role)]}}
                 for role in shape.roles if role in READ_ONLY_ROLES}
    flow = shape.flow()
    if infra_wait is None:
        infra_wait = fault == "connection-drop"  # the fault the wait exists for
    if infra_wait:
        flow["infra_wait"] = True
    config = {"version": 1, "roles": roles, "harnesses": harnesses, "flows": {shape_name: flow}}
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
        pids = _session_pids(records, _session_of(records, key))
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
    resumed = records.resume
    if resumed is None:
        return ["rule 4: a stopped flow was not resumed"]
    if resumed.timed_out:
        return ["rule 4: the resume did not return within its bound"]
    if resumed.untyped:
        out.append("rule 4: the resume raised an untyped exception")
    if not resumed.completed and not known_stop(resumed.stop_code):
        out.append(f"rule 4: the resume ended with {resumed.stop_code!r}, not a typed stop")
    events = engine.journal(records.store, records.flow_session)
    for event in events[resumed.journal_len:]:
        if event.get("event") == "intent" and event.get("step") in resumed.done_steps:
            out.append(f"rule 4: the resume started step {event['step']!r} again after it was done")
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


def check_rule6(records: Records) -> list[str]:
    """Rule 6, read-only steps changed nothing."""
    out = []
    after = fingerprint(records.repo)
    roles = records.env.roles
    steps = records.env.shape.steps
    if all(read_only_step(step, roles) for step in steps):
        if after != records.before:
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


# --- the whole pair ------------------------------------------------------------------------------

async def run_pair(env: Env, *, bound: float = BOUND) -> Records:
    """Run the flow, resume it if it stopped, and gather the records."""
    before = fingerprint(env.repo)
    first = await run_bounded(env, bound=bound)
    records = Records(env=env, store=env.store, repo=env.repo, before=before, first=first)
    if first.timed_out:
        # Cancel (wait_for already did), then kill every harness pid we can find.
        records.killed = kill_pids(harness_pids(records))
        return records
    if not first.completed:
        records.resume_ran = True
        records.resume = await run_bounded(env, resume=True, bound=bound)
        if records.resume.timed_out:
            records.killed = kill_pids(harness_pids(records))
    return records


# --- known gaps and the pairs -----------------------------------------------------------------------

#: A (shape, fault, target) that breaks a rule on main: ``("rule N", "#120x", "why")``.
KNOWN_GAPS: dict[tuple[str, str, str], tuple[str, str, str]] = {
    ("plain-step", "cut-off", "coder"): (
        "rule 2", "#1205",
        "a step with no declared outputs whose only turn ended max_tokens is recorded done"),
    ("plain-step", "refusal", "coder"): (
        "rule 2", "untracked",
        "a step with no declared outputs whose only turn ended refusal is recorded done"),
    ("plan-build", "denied-action", "planner"): (
        "rule 6", "untracked",
        "a read-only planner's refused edit leaves sneaky.txt in the workspace (the attempt "
        "stops with flow.no_edits_changed), and the retried planner is recorded done with the "
        "file still there"),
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
]
#: With ``flows.protections`` on (once it exists): a small subset.
PROTECTIONS_ON_PAIRS: list[tuple[str, str, str]] = [
    ("one-step", "cut-off", "coder"),
    ("plan-build", "exit-mid-turn", "planner"),
    ("parallel-merge", "denied-action", "reviewer"),
]


def full_pairs() -> list[tuple[str, str, str]]:
    return [(s.name, f, t) for s in SHAPES.values() for f in FAULTS for t in s.targets]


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
        marks.append(pytest.mark.xfail(strict=True, reason=f"{issue}: {rule}: {why}"))
    return pytest.param(*pair, protections, marks=marks, id="-".join((*pair, protections)))


def all_params() -> list:
    """The default set, the protections-on subset, then the rest of the full product."""
    params = [pair_param(p) for p in DEFAULT_PAIRS]
    params += [pair_param(p, protections="on") for p in PROTECTIONS_ON_PAIRS]
    params += [pair_param(p, full=True) for p in full_pairs() if p not in DEFAULT_PAIRS]
    return params
