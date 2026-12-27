"""What the dashboard's flow picture draws (#1270): a pure read of one flow's records.

``GET /api/sessions/<id>/picture`` for a flow (another session is a 404). The flow may run in
any process: everything comes from what it recorded, and nothing is guessed. Who did a piece
of work is taken, in this order, from its receipt or progress record, from the session it ran
in (usage records name a session, never a role), and, for work that has not started, from the
plan the flow recorded when it began (:mod:`garuda.flows.plan_record`). What none of them says
is ``null``, and the page prints "unknown"::

    {"session_id", "name", "task", "state": STATE, "word": str, "active": bool,
     "started_at", "finished_at": EPOCH | null, "now": EPOCH,        # the server's clock
     "steps_known": bool, "groups": [[STEP, ...], ...],              # a group ran together
     "harnesses": {KEY: {"runtime", "name", "model", "usage": USAGE}},
     "roles": {ROLE: USAGE}, "usage": USAGE}

    WORK = {"state": STATE, "word": str | null, "role", "harness": KEY | null, "planned": bool,
            "started_at", "finished_at": EPOCH | null, "sec": float | null,  # its measured time
            "session_id", "reason": str | null, "usage": USAGE}
    STEP = WORK + {"id", "step", "kind", "attempt": int | null,
                   "attempts": [{"attempt", "state", "word", "sec", "reason", "session_id",
                                 "role", "harness"}],
                   "lead": WORK + {"turn", "phase"} | null, "tasks": [TASK] | null,
                   "planned_members": [{"part", "role", "harness"}]}
    TASK = WORK + {"id", "name", "round", "agent", "text"}
    USAGE = {"sessions": int, "tokens": int | null, "tokens_state": COVER,
             "metered_usd", "reported_usd": float | null,         # two kinds, never added
             "metered_partial", "reported_partial": bool, "cost_state": COVER}
    COVER = "known" | "partial" | "unknown" | "none"                  # none: nothing ran yet

``STATE`` is one of the design system's: running, waiting, queued, completed, failed, crashed,
paused, cancelled, unknown. ``word`` replaces the state's usual word when a record says
something more exact. ``reported_usd`` is the harness's own estimate and ``metered_usd``
Garuda's accounting (#1271); they are never one number here.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

TASKS_MAX = 200
ATTEMPTS_MAX = 20
REASON_MAX = 500
TEXT_MAX = 400
_LABELS = {"working": "running", "queued": "queued", "waiting": "waiting", "crashed": "crashed",
           "completed": "completed", "success": "completed", "failed": "failed",
           "cancelled": "cancelled"}


class NotAFlow(Exception):
    """The session exists and is not a flow."""


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _int(value) -> int | None:
    return value if type(value) is int else None


def _cell(value, limit: int = 120) -> str | None:
    from garuda.interfaces.web.orchestrate import _cell as cell

    return cell(value, limit) if isinstance(value, str) and value else None


def _epoch(value) -> float | None:
    from garuda.core.read_model import _stamp

    parsed = _stamp(value)
    return parsed.timestamp() if parsed is not None else None


def _reason(stop) -> str | None:
    """A recorded stop's message, redacted, without the code it repeats."""
    from garuda.context.redact import redact_text

    stop = _dict(stop)
    text = stop.get("message") or stop.get("code")
    if not isinstance(text, str):
        return None
    code = stop.get("code")
    return _cell(redact_text(text.removeprefix(f"{code}: "))[0], REASON_MAX)


class _Sessions:
    """The step sessions' own records, each read once: the lookup from a session to its role."""

    def __init__(self, store):
        self._store = store
        self._found: dict[str, dict] = {}

    def __call__(self, session_id) -> dict:
        if not isinstance(session_id, str) or not session_id:
            return {}
        if session_id not in self._found:
            self._found[session_id] = self._read(session_id)
        return self._found[session_id]

    def _read(self, session_id: str) -> dict:
        from garuda.core.read_model import reported_model
        from garuda.observability.usage import usage_summary
        from garuda.runtime.session_state import ACTIVE_WORK

        try:
            meta = self._store.load_meta(session_id)
            role, state = _dict(meta.get("role")), _dict(meta.get("state"))
            over = state.get("work") is not None and state["work"] not in ACTIVE_WORK
            # A session started without a role still records its runtime segments: the same
            # place ``session_row`` reads, so Home and the picture name one harness.
            segments = _list(meta.get("runtime_segments"))
            segment = _dict(segments[-1]) if segments else {}
            asked = meta.get("model")
            if not isinstance(asked, str) or asked.startswith("acp:"):
                asked = None  # ``acp:<harness>`` names the harness, not a model
            told = usage_summary(meta) or {}
            return {"role": role.get("name"),
                    "reported": (told.get("cost_usd"), told.get("cost_complete") is True),
                    "runtime": role.get("runtime_id") or segment.get("runtime_id"),
                    "model": role.get("model_id") or reported_model(meta) or asked,
                    "started_at": _epoch(meta.get("created_at")),
                    "ended_at": _epoch(meta.get("updated_at")) if over else None,
                    "outcome": state.get("outcome") if over else None}
        except Exception:  # noqa: BLE001 - a session that cannot be read says nothing
            return {}

    def waiting(self, session_id) -> bool:
        """Whether a running session has an approval that someone can still answer."""
        from garuda.core.read_model import approvals

        if not isinstance(session_id, str) or not session_id:
            return False
        try:
            return any(not ask.get("expired") for ask in approvals(self._store, session_id))
        except Exception:  # noqa: BLE001
            return False


class _Picture:
    def __init__(self, store, session_id: str):
        self.flow_dir = Path(store.session_dir(session_id)) / "flow"
        self.sessions = _Sessions(store)
        self.harnesses: dict[str, dict] = {}
        self.used: dict[str, set[str]] = {}  # harness key: the sessions that ran on it
        self.roles: dict[str, set[str]] = {}  # role: the sessions it ran

    # -- who ------------------------------------------------------------------------------

    def harness(self, runtime, model) -> str | None:
        from garuda.interfaces.web.chat_runtimes import display_name

        runtime, model = _cell(runtime), _cell(model)
        if runtime is None:
            return None
        key = f"{runtime}/{model or ''}"
        self.harnesses.setdefault(key, {
            "runtime": runtime, "model": model,
            "name": "Garuda native" if runtime == "native" else display_name(runtime)})
        return key

    def work(self, state: str, *, record=None, sessions=(), planned=None, started=None,
             finished=None, word=None, reason=None, waits: bool = True) -> dict:
        """One piece of work: who does it (``record``, then its last session, then the plan),
        when, and in which sessions."""
        ids = [sid for sid in dict.fromkeys(sessions) if isinstance(sid, str) and sid]
        own, last, plan = _dict(record), self.sessions(ids[-1]) if ids else {}, _dict(planned)
        ran = bool(own.get("role") or own.get("runtime") or last.get("role") or last.get("runtime"))
        role = own.get("role") or last.get("role") or plan.get("role")
        runtime = own.get("runtime") or last.get("runtime") or plan.get("runtime")
        same = runtime == plan.get("runtime")
        model = (own.get("model") or last.get("model")
                 or (plan.get("model") if same else None))
        key = self.harness(runtime, model)
        if key is not None:
            self.used.setdefault(key, set()).update(ids)
        if _cell(role):
            self.roles.setdefault(_cell(role), set()).update(ids)
        if state == "running" and waits and any(self.sessions.waiting(sid) for sid in ids):
            state = "waiting"
        return {"state": state, "word": word, "role": _cell(role), "harness": key,
                "planned": not ran and bool(plan.get("role")),
                "started_at": started if started is not None else
                (self.sessions(ids[0]).get("started_at") if ids else None),
                "finished_at": finished, "session_id": ids[-1] if ids else None,
                "sec": None, "reason": reason, "sessions": ids}

    def credit(self, session_id) -> dict:
        """Count a session of an earlier attempt under the role and harness it ran as."""
        ran = self.sessions(session_id)
        role, key = _cell(ran.get("role")), self.harness(ran.get("runtime"), ran.get("model"))
        if role:
            self.roles.setdefault(role, set()).add(session_id)
        if key is not None:
            self.used.setdefault(key, set()).add(session_id)
        return {"role": role, "harness": key}

    def launch(self, step: str, attempt) -> dict:
        from garuda.flows import launches

        return (launches.read(self.flow_dir, step, attempt) or {}) if type(attempt) is int else {}

    # -- steps ----------------------------------------------------------------------------

    def step(self, step: dict, planned: dict, live: dict | None, pause: dict | None,
             flow: dict) -> list[dict]:
        """The step's nodes: one, or one per member of a parallel group."""
        name, attempts = step["id"], step["attempts"]
        open_here = live is not None and live.get("step") == name
        number = live.get("attempt") if open_here else None
        in_flight = open_here and not live.get("paused") and type(number) is int and all(
            a["attempt"] != number for a in attempts)
        last = attempts[-1] if attempts else None
        kind = planned.get("kind")
        if last is not None and last.get("kind") in ("delegate", "orchestrate"):
            kind = last["kind"]
        elif kind is None and last is not None and last.get("members") and not last.get("role"):
            kind = "parallel"
        history = [self._settled(a, flow, pause, name, a is last and not in_flight)
                   for a in attempts]
        reason = None
        if in_flight:
            state, word = ("running", None) if live.get("running") else ("crashed", None)
            if not live.get("running"):
                reason = "The flow's process stopped before this step recorded an outcome."
            if flow["cancelled"] and state == "crashed":
                state = "cancelled"
            launched = self.launch(name, number)
            started, finished = _epoch(live.get("started_at")), None
            sessions = [live.get("session_id") or launched.get("session_id")]
            current = {}
        elif last is not None:
            state, word, reason = (history[-1][k] for k in ("state", "word", "reason"))
            number = last["attempt"]
            finished = _epoch(last.get("finished_at"))
            started = _epoch(last.get("started_at"))
            sessions, current = [last.get("session_id")], last
        else:
            state, word = ("queued", None) if flow["continues"] else ("queued", "Not run")
            started = finished = None
            sessions, current = [], {}
        if kind is None and type(number) is int:
            kind = self._crew_kind(name, number)
        members = _list(planned.get("members"))
        base = {"step": _cell(name), "kind": kind, "attempt": number,
                "attempts": history[-ATTEMPTS_MAX:], "lead": None, "tasks": None,
                "planned_members": []}
        if in_flight:
            base["attempts"] = [*base["attempts"], {
                "attempt": number, "state": state, "word": word, "sec": None, "reason": reason,
                "session_id": next((s for s in sessions if s), None),
                "role": None, "harness": None}]
        timing = {"started": started, "finished": finished}
        took = history[-1]["sec"] if history and not in_flight else None
        nodes = self._nodes(name, kind, base, current, attempts, last, members, state, word,
                            reason, number, timing, sessions, in_flight)
        return nodes if kind == "parallel" else [{**node, "sec": took} for node in nodes]

    def _crew_kind(self, name, number) -> str | None:
        """What a step without a plan record is, when its progress records show a lead."""
        rows = self._progress(name, number)
        return ("orchestrate" if any(row.get("orchestrate") for row in rows)
                else "delegate") if rows else None

    def _progress(self, name, number) -> list[dict]:
        from garuda.flows.delegate import progress_path, read_progress

        try:
            return read_progress(progress_path(self.flow_dir, name, number))
        except OSError:
            return []

    def _nodes(self, name, kind, base, current, attempts, last, members, state, word, reason,
               number, timing, sessions, in_flight) -> list[dict]:
        if kind == "parallel":
            return self._group(name, base, current, members, state, word, reason, number,
                               timing, in_flight)
        if kind in ("delegate", "orchestrate"):
            lead, tasks = self._crew(name, number, current, members, state, in_flight, kind)
            row = self.work(state, word=word, reason=reason, waits=False, **timing)
            if any(w["state"] == "waiting" for w in (lead, *tasks) if w):
                row["state"] = "waiting"
            own = [sid for w in (lead, *tasks) if w for sid in w["sessions"]]
            row["sessions"] = list(dict.fromkeys([*own, *self._earlier(attempts, last)]))
            plan = [{"part": m.get("part"), "role": _cell(m.get("role")),
                     "harness": self.harness(m.get("runtime"), m.get("model"))}
                    for m in members if not (lead or tasks)]
            return [{**base, **row, "id": _cell(name), "lead": lead, "tasks": tasks,
                     "planned_members": plan}]
        row = self.work(state, record=current, sessions=[s for s in sessions if s],
                        planned=members[0] if len(members) == 1 else None, word=word,
                        reason=reason, **timing)
        if kind == "signoff" and row["state"] == "running":
            row["state"] = "waiting"
        row["sessions"] = list(dict.fromkeys([*self._earlier(attempts, last if not in_flight
                                                             else None), *row["sessions"]]))
        return [{**base, **row, "id": _cell(name)}]

    def _earlier(self, attempts, last) -> list[str]:
        """The sessions of the attempts before the drawn one: what they used counts too."""
        found = [sid for a in attempts if a is not last
                 for sid in (a.get("session_id"), *(m.get("session_id") for m in a["members"]))
                 if isinstance(sid, str) and sid]
        for sid in found:
            self.credit(sid)
        return found

    def _settled(self, attempt: dict, flow: dict, pause, step: str, newest: bool) -> dict:
        from garuda.core.read_model import QUOTA_STOP

        status, word = attempt.get("status"), None
        if status == "done":
            state = "completed"
        elif status == "quarantined":
            state, word = "crashed", "Quarantined"
        elif (attempt.get("pause") or _dict(attempt.get("stop")).get("code") == QUOTA_STOP
              or (newest and pause and flow["stopped_step"] in (step, None))):
            state = "paused"
            if attempt.get("pause") == "interrupted":
                word = "Interrupted"
        elif status == "stopped":
            state = "failed"
        else:
            state = "unknown"
        sec = attempt.get("duration_ms")
        return {"attempt": attempt.get("attempt"), "state": state, "word": word,
                "sec": sec / 1000 if type(sec) is int else None,
                "reason": _reason(attempt.get("stop")), "session_id": attempt.get("session_id"),
                **(self.credit(attempt["session_id"]) if attempt.get("session_id")
                   else {"role": None, "harness": None})}

    def _group(self, name, base, current, members, state, word, reason, number, timing,
               in_flight) -> list[dict]:
        recorded = {m.get("role"): m for m in _list(current.get("members"))}
        planned = {m.get("role"): m for m in members}
        roles = list(recorded or planned)
        if in_flight and not roles:
            roles = [r for r in _list(self.launch(name, number).get("members"))
                     if isinstance(r, str)]
        out = []
        for role in roles or [None]:
            member = recorded.get(role)
            own, own_word, own_reason = state, word, reason
            launched = self.launch(f"{name}:{role}", number) if role else {}
            if member is not None and state != "completed" and member.get("success") is True:
                own, own_word, own_reason = "completed", None, None  # another member stopped it
            sessions = [s for s in ((member or {}).get("session_id"),
                                    launched.get("session_id")) if s]
            # A receipt times the whole group. A member's own time is its session's.
            ran = self.sessions(sessions[0]) if sessions else {}
            ended = ran.get("ended_at")
            if in_flight and state == "running" and ran.get("outcome") in ("completed", "failed"):
                own = ran["outcome"]
            if ended is not None and timing["finished"] is not None:
                ended = min(ended, timing["finished"])
            row = self.work(own, record=member, sessions=sessions[:1], planned=planned.get(role),
                            word=own_word, reason=own_reason,
                            started=ran.get("started_at") or _epoch(launched.get("started_at")),
                            finished=ended)
            row["role"] = row["role"] or _cell(role)
            out.append({**base, **row, "id": _cell(f"{name}:{role}" if role else name)})
        return out

    # -- a lead and its tasks ----------------------------------------------------------------

    def _crew(self, name, number, current, members, state, in_flight, kind):
        """``(lead, tasks)`` of a delegate or orchestrate attempt; ``(None, [])`` before one."""
        if type(number) is not int:
            return None, []
        rows = self._progress(name, number)
        turns = _turns(rows)
        if not turns:  # its progress records are gone: the receipt's own rounds
            told = _dict(current.get("orchestrate")) if kind == "orchestrate" else current
            turns = {r["round"]: {"lead": {**_dict(r.get("lead")), "tasks": _list(r.get("tasks"))},
                                  "tasks": {_task_key(t): t for t in _list(r.get("tasks"))
                                            if isinstance(t, dict)}, "round": "settled"}
                     for r in _list(told.get("rounds"))
                     if isinstance(r, dict) and type(r.get("round")) is int}
        began = {row["label"]: _epoch(row.get("at")) for row in rows
                 if row.get("event") == "copy" and isinstance(row.get("label"), str)}
        start = next((row for row in rows if row.get("event") == "start"), {})
        settings = _dict(start.get("orchestrate") or _dict(current.get("orchestrate"))
                         or current.get("delegate"))
        agents = {name_: _dict(agent) for name_, agent in _dict(start.get("agents")).items()}
        plan = {m.get("part"): m for m in members}
        running = in_flight and state == "running"
        tasks = [self._task(name, number, turn, task, seen, agents, plan, began, running, kind)
                 for turn, seen in sorted(turns.items())
                 for task in _list(seen["lead"].get("tasks")) if isinstance(task, dict)]
        lead = self._lead(name, number, turns, rows, settings, plan.get("lead"), current, began,
                          state, running)
        return lead, tasks[:TASKS_MAX]

    def _task(self, step, number, turn, task, seen, agents, plan, began, running, kind) -> dict:
        ident = _task_key(task)
        label = ident if kind == "orchestrate" else f"r{turn}-{ident}"
        row = _dict(seen["tasks"].get(ident))
        agent = task.get("agent") if isinstance(task.get("agent"), str) else None
        planned = (plan.get(f"agent {agent}") or agents.get(agent)) if kind == "orchestrate" \
            else plan.get("worker")
        launched = self.launch(f"{step}:{label}", _int(row.get("reused_from")) or number)
        state, word = {"done": ("completed", None), "failed": ("failed", None),
                       "quota": ("paused", "Usage limit")}.get(row.get("status"), (None, None))
        if state is None:
            if row:
                state = "unknown"
            elif not running:
                state, word = "unknown", "Unfinished"
            else:
                state = "running" if launched or label in began else "queued"
        record = {**_dict(agents.get(agent)), **{k: row[k] for k in ("role", "runtime", "model")
                                                 if row.get(k)}} if row or launched or agents else {}
        out = self.work(state, record=record, planned=planned, word=word,
                        sessions=[row.get("session_id") or launched.get("session_id")],
                        started=_epoch(launched.get("started_at")),
                        finished=_epoch(row.get("settled_at") or row.get("at")),
                        reason=_cell(row.get("reason"), REASON_MAX))
        if out["started_at"] is None:
            out["started_at"] = began.get(label)
        if state == "queued":
            out["started_at"] = None
        text = task.get("task") if isinstance(task.get("task"), str) else None
        return {**out, "id": _cell(f"{step}:{label}", 200), "round": turn, "agent": _cell(agent),
                "name": _cell(str(ident or "").removeprefix(f"r{turn}-")),
                "text": _cell(" ".join(text.split()), TEXT_MAX) if text else None}

    def _lead(self, step, number, turns, rows, settings, planned, current, began, state,
              running) -> dict | None:
        last = max(turns, default=0)
        phase, turn, word, own = None, last or None, None, "completed"
        started = finished = None
        ids = [sid for _t, seen in sorted(turns.items())
               for sid in _list(seen["lead"].get("session_ids"))]
        final = _dict(current.get("final") or _dict(current.get("orchestrate")).get("final"))
        ids += _list(final.get("session_ids"))
        if running:
            seen = turns.get(last)
            deciding = seen is None or (seen["round"] is not None
                                        and seen["lead"].get("decision") == "tasks"
                                        and seen["round"] not in ("stalled", "refused"))
            if deciding:
                own, phase, turn = "running", "lead", last + 1
                for label in (f"lead-{turn}", f"lead-{turn}-retry", f"lead-{turn}-repair"):
                    launched = self.launch(f"{step}:{label}", number)
                    if launched.get("session_id"):
                        ids.append(launched["session_id"])
                    started = _epoch(launched.get("started_at")) or began.get(label) or started
            elif seen["lead"].get("decision") == "tasks" and seen["round"] is None:
                own, word, phase = "queued", "Waits for its tasks", "round"
            else:
                phase = "finishing"
        elif state != "completed":
            failed = any(r.get("event") == "lead" and r.get("status") == "failed" for r in rows)
            own, word = ("failed", None) if failed else ("completed", None) if turns \
                else ("unknown", "Unfinished")
        record = {"role": settings.get("lead"),
                  **({"runtime": current.get("runtime"), "model": current.get("model")}
                     if current else {})}
        out = self.work(own, record=record, sessions=ids, planned=planned, started=started,
                        finished=finished, word=word)
        if own != "running" and out["state"] != "waiting":
            out["started_at"] = None  # its turns have gaps between them: no single time
        return {**out, "id": _cell(f"{step}:lead", 200), "turn": turn, "phase": phase}


def _task_key(task: dict):
    return task.get("id") if isinstance(task.get("id"), str) else task.get("task")


def _turns(rows: list[dict]) -> dict[int, dict]:
    """Every settled lead turn with its tasks' records, for both kinds of step with a lead
    (``orchestrate._turns``; a delegate step calls a task's record ``worker``)."""
    from garuda.flows import orchestrate

    return orchestrate._turns([
        {**row, "event": "task", "id": row.get("task")} if row.get("event") == "worker" else row
        for row in rows])


# --- usage ----------------------------------------------------------------------------------


def _cover(known: int, exact: bool, sessions: int) -> str:
    return ("none" if not sessions else "unknown" if not known
            else "known" if exact and known == sessions else "partial")


def _untold(work: dict) -> int:
    """1 for agent work that ran and left no session on record: what it used is unknown."""
    agent = work.get("kind") not in ("check", "signoff", "delegate", "orchestrate")
    return int(agent and work["state"] != "queued" and not work["sessions"])


class _Usage:
    """Tokens and cost by session, from the usage ledger. ``runtime`` names a session's
    runtime: it tells which of the two costs a session without any is missing from.
    ``told``: the cost in a session's own record and whether it is complete, for a session
    the ledger has no reported cost of (its usage went to another ledger, or none)."""

    def __init__(self, rows: list[dict] | None, wanted: set[str], runtime,
                 told=lambda sid: (None, True)):
        from garuda.observability.ledger import DELTA, NATIVE, SNAPSHOT
        from garuda.observability.reported_cost import readings

        self.found: dict[str, dict[str, Any]] = {}
        self._runtime = runtime
        for row in rows or []:
            # A native step's subagents have sessions of their own under its root.
            sid = next((s for s in (row.get("session_id"), row.get("root_id")) if s in wanted), None)
            if sid is None or row.get("kind") not in (NATIVE, DELTA):
                continue
            mine = self._of(sid)
            total = row.get("total_tokens")
            if total is None and None not in (row.get("input_tokens"), row.get("output_tokens")):
                total = row["input_tokens"] + row["output_tokens"]
            if total is None:
                mine["tokens_exact"] = False
            else:
                mine["tokens"] = (mine["tokens"] or 0) + total
            if row["kind"] == NATIVE:
                if row.get("cost_usd") is None:
                    mine["metered_exact"] = False
                else:
                    mine["metered"] = (mine["metered"] or 0) + row["cost_usd"]
        units: dict[str, dict] = {}
        for part in readings(r for r in rows or [] if r.get("kind") == SNAPSHOT):
            if part["session"] not in wanted:
                continue
            mine = self._of(part["session"])
            units.setdefault(part["session"], {})[part["unit"]] = part["exact"]
            if part["added_usd"] is not None:
                mine["reported"] = (mine["reported"] or 0) + part["added_usd"]
            if part["dropped"]:
                mine["reported_exact"] = False
        for sid, seen in units.items():
            if not all(seen.values()):
                self.found[sid]["reported_exact"] = False
        for sid in wanted:
            if self.found.get(sid, {}).get("reported") is not None:
                continue
            cost, complete = told(sid)
            if cost is not None:
                self._of(sid).update(reported=cost, reported_exact=complete)

    def _of(self, sid: str) -> dict:
        return self.found.setdefault(sid, {"tokens": None, "tokens_exact": True, "metered": None,
                                           "reported": None, "metered_exact": True,
                                           "reported_exact": True})

    def total(self, sessions, untold: int = 0) -> dict:
        ids = set(sessions)
        rows = [self.found[sid] for sid in ids if sid in self.found]

        def add(key):
            values = [row[key] for row in rows if row[key] is not None]
            return round(sum(values), 8) if values else None

        with_tokens = [r for r in rows if r["tokens"] is not None]
        priced = [r for r in rows if r["metered"] is not None or r["reported"] is not None]
        costs = {}
        unpriced = [self._runtime(sid) for sid in ids
                    if self.found.get(sid, {}).get("metered") is None
                    and self.found.get(sid, {}).get("reported") is None]
        for kind, others in (("metered", lambda r: r in (None, "native")),
                             ("reported", lambda r: r != "native")):
            amount = add(kind)
            short = untold > 0 or any(others(r) for r in unpriced) \
                or not all(r[f"{kind}_exact"] for r in rows)
            costs.update({f"{kind}_usd": amount, f"{kind}_partial": amount is not None and short})
        return {"sessions": len(ids), "tokens": add("tokens"),
                "tokens_state": _cover(len(with_tokens), all(r["tokens_exact"] for r in rows),
                                       len(ids) + untold),
                **costs,
                "cost_state": _cover(len(priced), all(r["metered_exact"] and r["reported_exact"]
                                                      for r in rows),
                                     len(ids) + untold)}


_CACHE_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"files": None, "rows": None}


def _ledger_rows() -> list[dict] | None:
    """The usage ledger's token and cost rows, read again only when a file changed: this read
    is polled while a flow runs. ``None`` when the ledger cannot be read."""
    from garuda.observability.ledger import DELTA, NATIVE, SNAPSHOT, Ledger

    try:
        ledger = Ledger()
        files = tuple((str(path), stat.st_size, stat.st_mtime_ns)
                      for path in ledger.files() for stat in (path.stat(),))
        with _CACHE_LOCK:
            if _CACHE["files"] == files:
                return _CACHE["rows"]
        rows = [row for row in ledger.records() if row.get("kind") in (NATIVE, DELTA, SNAPSHOT)]
        with _CACHE_LOCK:
            _CACHE.update(files=files, rows=rows)
        return rows
    except Exception:  # noqa: BLE001 - usage is then unknown, never zero
        logger.debug("usage ledger unreadable", exc_info=True)
        return None


# --- the answer -----------------------------------------------------------------------------


def picture(store, session_id: str, *, asked: bool = False, now: float | None = None) -> dict:
    """The picture's data. ``asked``: this dashboard's own broker holds a request of this flow,
    which the flow's session files do not show, so the step in flight waits on the user."""
    from garuda.core import read_model
    from garuda.runtime.session_state import ACTIVE_WORK

    meta = store.load_meta(session_id)
    if meta.get("kind") != "flow":
        raise NotAFlow(session_id)
    row = read_model.session_row(store, meta)
    view = read_model.flow(store, session_id, meta) or {}
    pause = row.get("pause")
    active = row["state"].get("work") in ACTIVE_WORK and not row["crashed"]
    state = "paused" if pause else _LABELS.get(row.get("label"), "unknown")
    stop = _dict(view.get("stop"))
    facts = {"continues": active or bool(pause), "cancelled": state == "cancelled",
             "stopped_step": stop.get("step")}
    live = view.get("in_flight") if isinstance(view.get("in_flight"), dict) else None
    plan = {s.get("id"): s for s in _list(_dict(meta.get("flow_plan")).get("steps"))
            if isinstance(s, dict)}
    drawing = _Picture(store, session_id)
    groups = []
    for step in _list(view.get("steps")):
        nodes = drawing.step(step, _dict(plan.get(step["id"])), live, pause, facts)
        if asked and live and live.get("step") == step["id"]:
            for node in nodes:
                node["state"] = "waiting" if node["state"] == "running" else node["state"]
        groups.append(nodes)
    states = [node["state"] for group in groups for node in group]
    if state == "running" and "waiting" in states:
        state = "waiting"
    usage = _Usage(_ledger_rows(), {sid for nodes in groups for node in nodes
                                    for sid in node["sessions"]}
                   | {sid for ids in drawing.used.values() for sid in ids},
                   lambda sid: drawing.sessions(sid).get("runtime"),
                   lambda sid: drawing.sessions(sid).get("reported") or (None, True))

    def priced(work: dict) -> dict:
        return {**{k: v for k, v in work.items() if k != "sessions"},
                "usage": usage.total(work["sessions"], _untold(work))}

    every = {sid for nodes in groups for node in nodes for sid in node["sessions"]}
    out = [[{**priced(node), "lead": priced(node["lead"]) if node["lead"] else None,
             "tasks": None if node["tasks"] is None else [priced(t) for t in node["tasks"]]}
            for node in nodes] for nodes in groups]
    ends = [node["finished_at"] for nodes in groups for node in nodes if node["finished_at"]]
    finished = None if active else max([*ends, _epoch(meta.get("updated_at")) or 0]) or None
    return {"session_id": session_id, "name": _cell(view.get("name")) or _cell(row.get("name")),
            "task": _cell(" ".join(str(row.get("typed_task") or row.get("task") or "").split()),
                          TEXT_MAX),
            "state": state, "word": "Interrupted" if _dict(pause).get("kind") == "interrupted"
            else None, "active": active, "started_at": _epoch(meta.get("created_at")),
            "finished_at": finished, "now": time.time() if now is None else now,
            "steps_known": _dict(view.get("coverage")).get("declarations") == "complete",
            "reason": (_reason(stop) or next((n["reason"] for g in groups for n in g
                                              if n["state"] == state and n["reason"]), None))
            if state in ("failed", "paused", "crashed") else None,
            "groups": out,
            "harnesses": {key: {**found, "usage": usage.total(drawing.used.get(key, ()))}
                          for key, found in drawing.harnesses.items()},
            "roles": {role: usage.total(ids) for role, ids in drawing.roles.items()},
            "usage": usage.total(every, sum(_untold(n) for nodes in groups for n in nodes))}
