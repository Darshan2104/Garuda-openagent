"""Crash continuation: resume a checked flow whose parent died hard mid-step.

A flow parent killed by SIGKILL, the OOM killer or a reboot leaves its running
step attempt with an intent and no receipt. Such an attempt is never replayed
blind. A **checked** flow (``--check``) ran that attempt in an owned worker
under a Linux subreaper, so ``garuda flow resume`` can settle it automatically,
but only when Garuda proves the attempt's whole process tree is gone:

1. the journal ends with that attempt's intent, and it is the only unsettled one;
2. the flow's recorded owner is dead (``owner_liveness`` by start identity);
3. the attempt's launch record (:mod:`garuda.flows.launches`) shows it ran under
   the ``linux-subreaper`` backend and names its supervisor and, once activation
   began, its worker command; both are proved dead by pid and start identity
   (a group each led is empty too);
4. the parent lease owner the attempt ran under is dead, and no live process
   carries its lineage token (``descendant_scan``), which covers any descendant
   that left the supervisor's tree;
5. what ``garuda runtime recover`` proves holds: every step worker is gone,
   every recorded confined container is absent, and the dead owner's leases and
   slots are reclaimed; afterwards no live lease and no capacity slot names the
   flow.

The crashed attempt is then recorded as a stopped ``flow.interrupted`` attempt
(its receipt, so the journal keeps two entries per attempt) and the flow
continues with the next attempt. If any fact cannot be proved nothing is
written: the attempt stays quarantined and the refusal says what is uncertain
and which command comes next. Unchecked CLI flows are never continued this way,
and neither is a ``delegate`` step's attempt (#1172), which runs several owned
sessions at once, nor an owned parallel group's attempt (#1207), which runs one
owned worker per member. An ``orchestrate`` step's attempt (#1242) is, when it never started
writing into the workspace and facts 3 to 5 hold for every session its progress records
say it launched (:func:`garuda.flows.orchestrate_owned.crash_sessions`).

A **dashboard-started** (owned) flow, checked or not, runs every step in the
same owned worker under the same subreaper and writes the same launch record,
so ``owned=True`` proves the same facts for it. Its owned flow gateway's resume
(``POST /api/scenarios/resume``) is the only way it continues (never
``garuda flow resume``); there the flow's owner, the attempt's lease owner and
the operation's owner are the dashboard process that ran it.
"""

from __future__ import annotations

import datetime as _dt

from garuda.flows import engine, launches

#: Recorded ``flow_stop`` code of a flow whose owner died, settled by recovery.
OWNER_LOST = "flow.owner_lost"
UNSETTLED = "flow.interrupted_unsettled"
#: The crashed attempt's processes ran on another host or pid namespace (or it is
#: not recorded where): "absent here" proves nothing about them.
HOST_UNPROVED = "flow.owner_host_unproved"


def _identity(value) -> bool:
    return (isinstance(value, dict) and type(value.get("pid")) is int and value["pid"] > 1
            and isinstance(value.get("identity"), str)
            and value["identity"] not in {"", "unknown"} and type(value.get("pgid")) is int)


def _recover(store, flow_session: str) -> None:
    """What ``garuda runtime recover --session FLOW`` does, raising its refusal."""
    from garuda.runtime.recovery import recover

    recover(store, flow_session, release_dead_owner=True)
    try:
        from garuda.acp.approval_channel import withdraw_dead_session_approvals

        withdraw_dead_session_approvals(store, flow_session)
    except Exception:  # noqa: BLE001 - parked approvals of a dead flow are advisory here
        pass


def _holdings_refusal(store, flow_session: str) -> str | None:
    """Why ``runtime recover`` would not release the flow, read only, or None.

    What the dry proof can check without writing: every step worker and every
    recorded confinement container is gone (Docker is asked by name, nothing is
    removed), and each lease and capacity slot naming the flow has a dead,
    unquarantined owner that recovery may reclaim.
    """
    from garuda.runtime.capacity import CapacityStore
    from garuda.runtime.ownership import reclaim_refusal
    from garuda.runtime.recovery import (
        RecoveryError,
        _dead_owner_leases,
        _prove_flow_executors_gone,
    )

    try:
        _prove_flow_executors_gone(store, flow_session)
        _dead_owner_leases(flow_session, None)
        slots = CapacityStore().slots_for_session(flow_session)
    except RecoveryError as exc:
        return f"recovery would refuse ({exc})"
    except Exception as exc:  # noqa: BLE001 - unreadable holdings prove nothing
        return f"its leases, slots or step records cannot be read ({exc})"
    for slot in slots:
        refusal = ("it is queue- or loan-bound" if "queue" in slot or "loan" in slot else
                   reclaim_refusal(slot.get("owner") or {},
                                   quarantined=slot.get("quarantined", False) is not False,
                                   scan_descendants=False))
        if refusal is not None:
            return f"capacity slot {slot.get('holder')} cannot be reclaimed: {refusal}"
    return None


def applies(meta: dict, *, owned: bool = False) -> bool:
    """Whether ``meta`` is a checked CLI flow (``owned``: a dashboard-started flow,
    checked or not) that may have died hard mid-step."""
    policy = meta.get("publication_policy")
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    kind = policy.get("kind") if isinstance(policy, dict) else None
    if owned:
        started = (kind in {"owned-flow", "flow-verification"}
                   and isinstance(meta.get("flow_operation"), dict)
                   and meta.get("launch_kind") != "run")
    else:
        started = kind == "flow-verification" and meta.get("flow_operation") is None
    return (started and "background_operation" not in meta
            and meta.get("flow_verification_phase") is None
            and meta.get("flow_verification_commit") is None
            and (meta.get("flow_state") == "running"
                 or (meta.get("flow_state") == "interrupted" and stop.get("code") == OWNER_LOST)))


def owned_resume_hint(flow_session: str) -> str:
    """The owned resume a dashboard-started flow continues through."""
    return ("the dashboard's owned resume (POST /api/scenarios/resume with "
            f'{{"operation_id": "<new UUIDv4>", "session_id": "{flow_session}"}})')


def prove(store, flow_session: str, meta: dict, *, recover=None, owned: bool = False,
          dry: bool = False) -> dict | None:
    """The proof that a crashed checked step attempt's tree is gone, or None.

    None: the flow is not a crashed checked flow (``owned``: a crashed
    dashboard-started flow) with an unsettled attempt (the caller's usual
    handling applies). Raises :class:`engine.FlowStopped` with the uncertainty
    and the next command when anything cannot be proved. May reclaim the dead
    owner's holdings (``recover``, as ``garuda runtime recover`` does); writes
    nothing else. ``dry`` writes nothing at all: it proves every process fact
    but neither reclaims nor checks the holdings (the owned gateway's admission
    check, before it holds the flow's resume claim), and returns only
    ``{"dry": True, ...}``: the full proof must still run before anything settles.
    """
    from garuda.runtime.ownership import descendant_scan, owner_liveness

    if not applies(meta, owned=owned):
        return None
    pending = engine.unsettled_attempts(store, flow_session)
    if not pending:
        return None
    step, attempt = pending[-1]
    flow = meta.get("flow")
    name = (flow.get("name") if isinstance(flow, dict) else None) or "NAME"
    if owned:
        label = "dashboard flow"
        resume = owned_resume_hint(flow_session)
        new_flow = ("the attempt cannot be continued; inspect the workspace (`git status`) and "
                    "start a new flow from the dashboard")
    else:
        label = "checked flow"
        resume = f"`garuda flow resume {flow_session}`"
        new_flow = (f"the attempt cannot be continued; inspect the workspace (`git status`) and "
                    f"start a new flow: `garuda flow run {name} --check ...`")
    recover_next = (f"run `garuda runtime recover --session {flow_session}`, which says what is "
                    f"still held; once it succeeds, {resume} continues the flow")

    def refuse(why: str, next_step: str):
        raise engine.FlowStopped(
            UNSETTLED,
            f"{label} {flow_session} lost its process while step {step} (attempt {attempt}) "
            f"was running, and Garuda cannot prove that attempt's whole process tree is gone: "
            f"{why}. The attempt stays quarantined and is never replayed. Next: {next_step}",
            step=step)

    if len(pending) != 1:
        refuse(f"{len(pending)} launched attempts never settled", new_flow)
    entries = engine.journal(store, flow_session)
    last = entries[-1] if entries else {}
    if last.get("event") != "intent" or (last.get("step"), last.get("attempt")) != (step, attempt):
        refuse("the flow journal does not end with that attempt's intent", new_flow)
    if meta.get("flow_state") == "running":
        state = meta.get("state") if isinstance(meta.get("state"), dict) else {}
        owner = state.get("owner")
        alive = owner_liveness(owner) if isinstance(owner, dict) else None
        if alive is True:
            raise engine.FlowStopped(
                "flow.recovery_required",
                f"{label} {flow_session} is still running (pid {owner.get('pid')}); wait for "
                "it, or stop it with SIGTERM (its step settles as flow.interrupted), then "
                f"{resume}", step=step)
        if alive is None:
            raise engine.FlowStopped(
                "flow.recovery_required",
                f"{label} {flow_session} is still recorded running and its process cannot be "
                f"proved gone; {recover_next}", step=step)
    from garuda.flows.delegate import PROGRESS_SUFFIX
    from garuda.flows.orchestrate_owned import crash_sessions

    directory = engine.flow_dir(store, flow_session)
    sessions, why = crash_sessions(directory, step, attempt)
    if why is not None:
        refuse(f"it is an orchestrate step's attempt and {why}", new_flow)
    if sessions is None and (directory / "progress"
                             / f"{step}-{attempt}{PROGRESS_SUFFIX}").exists():
        # A delegate attempt (#1172) runs several owned sessions at once and has no
        # single launch record: its crash is never continued.
        refuse("it is a delegate step's attempt, whose several owned sessions and their "
               "records are never continued after the flow's process died", new_flow)
    if sessions is None:
        record = launches.read(directory, step, attempt)
        records = [record]
    else:
        record, records = None, sessions
    if isinstance(record, dict) and record.get("kind") == launches.GROUP_KIND:
        # An owned parallel group's attempt (#1207), as its own record says: one
        # owned worker per member, each with its own launch record.
        refuse("it is a parallel group's attempt, whose several owned workers are never "
               "continued after the flow's process died", new_flow)
    from garuda.runtime.ownership import same_host_refusal

    state = meta.get("state") if isinstance(meta.get("state"), dict) else {}
    flow_owner = state.get("owner") if meta.get("flow_state") == "running" else None
    # One record per owned worker: a plain step's one, or every session's of an
    # orchestrate attempt, all launched under one lease owner.
    for record in records:
        if (record is None or record.get("backend") != "linux-subreaper"
                or not _identity(record.get("supervisor"))
                or not _identity(record.get("parent_owner"))
                or not isinstance(record.get("session_id"), str)):
            refuse("no launch record shows the attempt's owned worker ran under Garuda's Linux "
                   "subreaper with recorded identities", new_flow)
        command = record.get("command")
        if record.get("phase") == "active" and not _identity(command):
            refuse("the worker's launch was acknowledged without a usable identity", new_flow)
        if record.get("phase") == "activating":
            refuse("the worker was being activated and its identity was never recorded", new_flow)
        if record.get("phase") not in {"prepared", "active"}:
            refuse("the attempt's launch record is incomplete", new_flow)
        # Every liveness and /proc fact below is about this kernel's pid namespace:
        # refuse unless the attempt's processes and the flow's owner ran in it.
        elsewhere = same_host_refusal(record.get("host"), [
            who for who in (record["supervisor"], command, record["parent_owner"], flow_owner)
            if isinstance(who, dict)])
        if elsewhere is not None:
            raise engine.FlowStopped(
                HOST_UNPROVED,
                f"{label} {flow_session} lost its process while step {step} (attempt {attempt}) "
                f"was running, and Garuda cannot prove that attempt ran on this host: {elsewhere}. "
                "A process that is absent here may still run there, so the attempt stays "
                f"quarantined and is never replayed. Next: resume from the host (and pid "
                f"namespace) whose dashboard or flow ran it, or {new_flow}", step=step)
        for role, who in (("subreaper supervisor", record["supervisor"]), ("worker", command)):
            if who is None:
                continue
            alive = owner_liveness(who)
            if alive is not False:
                refuse(f"the step's {role} (pid {who['pid']}) "
                       + ("is still running" if alive else "cannot be proved gone"),
                       "wait for it to exit (it closes its tree when its parent dies), then "
                       f"{resume} again")
        parent = record["parent_owner"]
        if owner_liveness(parent) is not False:
            refuse(f"the lease owner the attempt ran under (pid {parent['pid']}) is not proved dead",
                   recover_next)
        if parent != records[0]["parent_owner"]:
            refuse("its sessions ran under different lease owners", new_flow)
    if dry:
        survivors, why = descendant_scan(parent)
        if survivors is None:
            refuse(f"its descendants cannot be inspected ({why})", recover_next)
        if survivors:
            refuse(f"process(es) {', '.join(map(str, survivors))} still carry its lineage",
                   f"stop them, then {resume} again")
        why = _holdings_refusal(store, flow_session)
        if why is not None:
            refuse(why, recover_next)
        return {"dry": True, "step": step, "attempt": attempt}
    if meta.get("flow_state") == "running":
        try:
            (recover or _recover)(store, flow_session)
        except Exception as exc:  # noqa: BLE001 - every refusal keeps the quarantine
            refuse(f"recovery refused ({exc})", recover_next)
        current = store.load_meta(flow_session)
        stop = current.get("flow_stop") if isinstance(current.get("flow_stop"), dict) else {}
        if current.get("flow_state") != "interrupted" or stop.get("code") != OWNER_LOST:
            refuse("recovery did not record the flow interrupted", recover_next)
    survivors, why = descendant_scan(parent)
    if survivors is None:
        refuse(f"its descendants cannot be inspected ({why})", recover_next)
    if survivors:
        refuse(f"process(es) {', '.join(map(str, survivors))} still carry its lineage",
               f"stop them, then {resume} again")
    from garuda.runtime.capacity import CapacityStore
    from garuda.workspace.lease import LeaseStore

    try:
        held = LeaseStore().live_holders_for_session(flow_session)
        slots = CapacityStore().slots_for_session(flow_session)
    except Exception as exc:  # noqa: BLE001
        refuse(f"its leases and capacity slots cannot be read ({exc})", recover_next)
    if held:
        refuse(f"a live workspace lease still names the flow (pid {held[0].pid})", recover_next)
    if slots:
        refuse(f"capacity slot {slots[0]['holder']} still names the flow", recover_next)
    return {"version": 1, "step": step, "attempt": attempt,
            "session_id": record["session_id"] if sessions is None else None,
            **({"orchestrate": True, "sessions": [
                {key: row.get(key) for key in ("label", "session_id", "supervisor", "command")}
                for row in records]} if sessions is not None else {}),
            "backend": "linux-subreaper", "supervisor": dict(record["supervisor"]),
            "command": dict(command) if command else None,
            "parent_owner": dict(parent), "host": dict(record["host"]),
            **({"owned": True} if owned else {}),
            "proved": ["flow owner dead", "supervisor dead", "worker dead",
                       "lease owner dead", "no process carries its lineage",
                       "step workers and recorded containers gone", "no live lease",
                       "no capacity slot"],
            "proved_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")}
