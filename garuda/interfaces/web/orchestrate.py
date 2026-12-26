"""A flow's orchestrate steps as the session page draws them (#1243): a pure read.

``GET /api/sessions/<id>`` adds ``flow.orchestrate`` for a flow that has an attempt of an
orchestrate step (#1234), and only then: every other session's answer is unchanged. The
flow may run in any process (a terminal's ``garuda flow run``): everything comes from the
attempt's progress records (:func:`garuda.flows.delegate.read_progress`, which skips a
half-written line, grouped by ``orchestrate._turns``), its receipt and the stored notes,
plan and summary (:func:`garuda.flows.artifacts.load`, digests checked)::

    [{"step": ID, "attempts_total": int, "attempts": [ATTEMPT, ...]}]   # newest first

    ATTEMPT = {"attempt": int, "state": "running" | "interrupted" | a receipt's status,
               "paused": bool, "started_at", "updated_at": ISO | null,
               "lead": ROLE, "max_rounds", "max_parallel": int | null,
               "lead_runtime", "lead_model": str | null,         # once the attempt settled
               "leads": [{"turn": int, "sessions": [ID]}],       # each settled lead turn
               "silence": {"silence_sec", "tool_silence_sec", "external_only"} | null,
               "agents": [{"name", "role", "runtime", "model", "web"}],
               "now": {"phase": "lead" | "round" | "finishing",
                       "turn": int, "retry": bool} | null,       # while it runs
               "rounds": [{"round": int, "retried": bool, "reused_from": int | null,
                           "combined": {"status", "code", "paths"} | null, "tasks": [TASK]}],
               "plan": TEXT | null, "plan_turn": int | null,     # the lead's latest plan
               "earlier_plans": [{"turn": int, "plan": TEXT}],   # those before it, newest first
               "summary": TEXT | null, "summary_by": "lead" | "garuda" | null,
               "warning", "stop": {"code", "message"} | null,
               "applied": {"status", "code", "paths"} | null,    # the final combine
               "sessions": int | null, "reused": {"from", "turns", "tasks", "sessions"} | null,
               "unreadable": true?}
    TASK = {"id", "agent", "role", "runtime", "model", "web", "status", "reason", "error",
            "task": TEXT, "paths": [str], "paths_total": int, "inputs": [str],
            "changed": [str], "changed_total": int, "session_id", "reused_from",
            "notes": TEXT | null}
    TEXT = {"text": str, "chars": int, "cut": bool} | {"unavailable": true}
           | {"omitted": true}

A task's ``status`` is its record's (``done``, ``failed``, ``quota``); without a record it is
``running`` (its copy exists: its agent runs, or waits for a free harness slot) or
``waiting`` while the attempt runs, and ``unfinished`` afterwards.

Agents write the task text, notes, plan, summary and file names, so every one is bounded
here (each text, each list, and :data:`TEXT_BUDGET` characters for the whole answer, newest
attempt first) and stripped of control characters; the page prints them as plain text.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from garuda.flows.prompting import DELEGATE_NOTES_MAX

logger = logging.getLogger(__name__)

#: The longest text of each kind in the answer, in characters.
TASK_MAX = 4_000
NOTES_MAX = DELEGATE_NOTES_MAX
PLAN_MAX = 16_000
SUMMARY_MAX = 64_000
#: All texts of one answer together; what no longer fits is marked ``omitted``.
TEXT_BUDGET = 300_000
#: Attempts listed per step (the newest), and names listed per task.
ATTEMPTS_MAX = 10
NAMES_MAX = 50
NAME_CHARS = 300
RECEIPT_MAX = 4 * 1024 * 1024
#: Control characters (tab and newline stay), lone surrogates and bidirectional overrides.
_UNPRINTABLE = re.compile(
    "[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069\ud800-\udfff]")


def _cell(value, limit: int = 80) -> str | None:
    from garuda.flows.orchestrate import _cell as cell

    return None if value is None else cell(value, limit)


def _int(value) -> int | None:
    return value if type(value) is int else None


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _names(value) -> list[str]:
    return [_cell(name, NAME_CHARS) for name in value[:NAMES_MAX]] if isinstance(value, list) else []


def _session(value) -> str | None:
    from garuda.core.sessions import validate_session_ref

    try:
        return validate_session_ref(value) and value if isinstance(value, str) else None
    except ValueError:
        return None


class _Texts:
    """Bounded texts, drawn from one budget."""

    def __init__(self, flow_dir: Path):
        self.flow_dir = flow_dir
        self.left = TEXT_BUDGET

    def text(self, value, limit: int) -> dict | None:
        if not isinstance(value, str) or not value:
            return None
        if self.left <= 0:
            return {"omitted": True}
        room = min(limit, self.left)
        shown = _UNPRINTABLE.sub("\ufffd", value[:room].replace("\r\n", "\n"))
        self.left -= len(shown)
        return {"text": shown, "chars": len(value), "cut": len(value) > room}

    def artifact(self, ref, kind: str, limit: int) -> dict | None:
        """A recorded artifact's text; one that is gone or changed is ``unavailable``."""
        from garuda.flows import artifacts as art

        if ref is None:
            return None
        if self.left <= 0:
            return {"omitted": True}
        try:
            loaded = art.ArtifactRef.from_dict(ref)
            if loaded.type != kind:
                return {"unavailable": True}
            return self.text(art.load(self.flow_dir, loaded,
                                      workspace_version=loaded.workspace_version), limit)
        except Exception:  # noqa: BLE001 - a record is data: said on the page, never an error
            return {"unavailable": True}


def _receipt(flow_dir: Path, step: str, attempt: int) -> dict:
    """The attempt's receipt (its outputs' paths and warning), or ``{}``."""
    try:
        with (flow_dir / "receipts" / f"{step}-{attempt}.json").open("rb") as handle:
            raw = handle.read(RECEIPT_MAX + 1)
        return _dict(json.loads(raw)) if len(raw) <= RECEIPT_MAX else {}
    except (OSError, ValueError):
        return {}


def _coded(value) -> dict | None:
    value = _dict(value)
    if not value.get("code") and not value.get("message"):
        return None
    return {"code": _cell(value.get("code"), 120), "message": _cell(value.get("message"), 1_000)}


def _combined(value) -> dict | None:
    value = _dict(value)
    if not value:
        return None
    return {"status": _cell(value.get("status"), 20), "paths": _int(value.get("paths")),
            "code": _cell(value.get("code") or value.get("reason"), 120)}


def _task(texts: _Texts, task: dict, row: dict | None, agents: dict, missing: tuple) -> dict:
    """One task: what the lead asked (``task``) and what its record says (``row``)."""
    who = _dict(agents.get(task.get("agent")))
    row = row if row is not None else {"status": missing[0], "reason": missing[1]}
    changed = row.get("changed") if isinstance(row.get("changed"), list) else []
    paths = task.get("paths") if isinstance(task.get("paths"), list) else []
    ran = {**who, **{key: row[key] for key in ("role", "runtime", "model", "web")
                     if row.get(key) is not None}}
    return {"id": _cell(task.get("id")), "agent": _cell(task.get("agent")),
            **{key: _cell(ran.get(key), 120) for key in ("role", "runtime", "model")},
            "web": ran.get("web") is True, "status": _cell(row.get("status"), 20),
            "reason": _cell(row.get("reason"), 1_000), "error": _cell(row.get("error"), 500),
            "task": texts.text(task.get("task"), TASK_MAX),
            "paths": _names(paths), "paths_total": len(paths),
            "inputs": _names(task.get("inputs")), "changed": _names(changed),
            "changed_total": max(_int(row.get("changed_total")) or 0, len(changed)),
            "session_id": _session(row.get("session_id")),
            "reused_from": _int(row.get("reused_from")),
            "notes": texts.artifact(row.get("notes"), "notes", NOTES_MAX)}


def _lead_turns(leads: list[dict], final: dict) -> list[dict]:
    """Every settled lead turn with its sessions, oldest first: a retried turn has two."""
    if type(final.get("turn")) is int and all(lead.get("turn") != final["turn"] for lead in leads):
        leads = [*leads, final]  # Garuda wrote the summary: the turn's reply was unusable
    out = []
    for lead in leads:
        ids = lead.get("session_ids") if isinstance(lead.get("session_ids"), list) else []
        out.append({"turn": lead.get("turn"), "sessions": [s for s in map(_session, ids[:4]) if s]})
    return out


def _silence(start: dict) -> dict | None:
    """The silence limits the attempt recorded for each of its sessions."""
    found = _dict(start.get("silence"))
    out = {key: found[key] for key in ("silence_sec", "tool_silence_sec")
           if type(found.get(key)) in (int, float) and found[key] > 0}
    return {**out, "external_only": found.get("external_only") is True} if out else None


def _now(turns: dict, rows: list[dict], copies: set) -> dict:
    """What a running attempt does now, from its last settled lead turn."""
    last = max(turns, default=0)
    failed = any(row.get("event") == "lead" and row.get("status") == "failed" for row in rows)
    seen = turns.get(last)
    if failed or (seen and (seen["lead"].get("decision") != "tasks"
                            or seen["round"] in ("stalled", "refused"))):
        return {"phase": "finishing", "turn": last, "retry": False}
    if seen and seen["round"] is None:
        return {"phase": "round", "turn": last, "retry": False}
    return {"phase": "lead", "turn": last + 1, "retry": f"lead-{last + 1}-retry" in copies}


def _rounds(texts: _Texts, turns: dict, receipt: dict, agents: dict, copies: set,
            running: bool) -> list[dict]:
    """Every round, newest texts first in the budget, oldest round first in the answer."""
    recorded = {entry.get("round"): entry for entry in receipt.get("rounds") or []
                if isinstance(entry, dict)}
    asked = {turn: seen for turn, seen in turns.items() if seen["lead"].get("decision") == "tasks"}
    out = []
    for number in sorted({n for n in (*recorded, *asked) if type(n) is int}, reverse=True):
        entry = _dict(recorded.get(number))
        seen = asked.get(number)
        told = seen["lead"] if seen else _dict(entry.get("lead"))
        if seen:
            tasks = [task for task in told.get("tasks") or [] if isinstance(task, dict)]
            rows = seen["tasks"]
        else:  # its progress records are gone: the receipt's own rows
            tasks = [task for task in entry.get("tasks") or [] if isinstance(task, dict)]
            rows = {task.get("id"): task for task in tasks}
        out.append({
            "round": number, "retried": told.get("retried") is True,
            "reused_from": _int(told.get("reused_from")),
            "combined": _combined(entry.get("combined")),
            "tasks": [_task(texts, task, rows.get(task.get("id")), agents,
                            (("running", None) if task.get("id") in copies else ("waiting", None))
                            if running else
                            ("unfinished", "the step stopped before this task finished"))
                      for task in tasks]})
    return out[::-1]


def _attempt(flow_dir: Path, texts: _Texts, step: str, number: int, projected: dict | None,
             live: dict | None) -> dict | None:
    """One attempt, or None when it is not one of an orchestrate step."""
    from garuda.flows import orchestrate
    from garuda.flows.delegate import progress_path, read_progress

    settled = projected is not None
    if settled and projected.get("kind") != "orchestrate":
        return None
    try:
        rows = read_progress(progress_path(flow_dir, step, number))
    except OSError:
        rows = []
    start = next((row for row in rows if row.get("event") == "start"
                  and isinstance(row.get("orchestrate"), dict)), None)
    if start is None and not settled:
        return None  # a delegate step's file, or nothing recorded yet
    running = not settled and bool(live and live.get("running"))
    receipt = _receipt(flow_dir, step, number) if settled else {}
    out: dict = {"attempt": number,
                 "state": projected.get("status") if settled else "running" if running
                 else "interrupted"}
    try:
        start = start or {}
        settings = _dict(start.get("orchestrate") or receipt.get("orchestrate"))
        plans = _dict(receipt.get("agent_role_plans"))
        agents = {name: {"role": agent.get("role"), "web": agent.get("web"),
                         "runtime": _dict(plans.get(name)).get("runtime_id"),
                         "model": _dict(plans.get(name)).get("model_id"),
                         **_dict(_dict(start.get("agents")).get(name))}
                  for name, agent in _dict(settings.get("agents")).items()
                  if isinstance(agent, dict)}
        turns = orchestrate._turns(rows)
        copies = {row.get("label") for row in rows if row.get("event") == "copy"
                  and isinstance(row.get("label"), str)}
        leads = [seen["lead"] for _turn, seen in sorted(turns.items())]
        plans_told = [lead for lead in reversed(leads) if lead.get("plan")]
        planned = plans_told[0] if plans_told else {}
        lead_plan = _dict(receipt.get("role_plan"))
        summary_ref = next((ref for ref in receipt.get("outputs") or []
                            if isinstance(ref, dict) and ref.get("type") == "summary"), None) \
            or next((lead["summary"] for lead in reversed(leads) if lead.get("summary")), None)
        by_garuda = _dict(receipt.get("final")).get("decision") == "garuda_summary"
        combines = [row for row in rows if row.get("event") == "combine"]
        reused = _dict(receipt.get("reused"))
        stop = _coded(receipt.get("stop"))
        out.update({
            "paused": bool(settled and (projected.get("pause")
                                        or (stop or {}).get("code") == "flow.quota_wait")),
            "started_at": _cell(receipt.get("started_at") or start.get("at"), 40),
            "updated_at": _cell(rows[-1].get("at") if rows else receipt.get("recorded_at"), 40),
            "lead": _cell(settings.get("lead")),
            "lead_runtime": _cell(lead_plan.get("runtime_id"), 120),
            "lead_model": _cell(lead_plan.get("model_id"), 120),
            "leads": _lead_turns(leads, _dict(receipt.get("final"))),
            "silence": _silence(start),
            "max_rounds": _int(settings.get("max_rounds")),
            "max_parallel": _int(settings.get("max_parallel")),
            "agents": [{"name": _cell(name), "web": agent.get("web") is True,
                        **{key: _cell(agent.get(key), 120) for key in ("role", "runtime", "model")}}
                       for name, agent in agents.items()],
            "now": _now(turns, rows, copies) if running else None,
            "summary": texts.artifact(summary_ref, "summary", SUMMARY_MAX),
            "summary_by": ("garuda" if by_garuda else "lead") if summary_ref else None,
            "plan": texts.artifact(planned.get("plan"), "plan", PLAN_MAX),
            "plan_turn": _int(planned.get("turn")),
            "rounds": _rounds(texts, turns, receipt, agents, copies, running),
            "earlier_plans": [{"turn": _int(lead.get("turn")),
                               "plan": texts.artifact(lead["plan"], "plan", PLAN_MAX)}
                              for lead in plans_told[1:]],
            "warning": _coded(receipt.get("warning")), "stop": stop,
            "applied": _combined(receipt.get("combine") or (combines[-1] if combines else None)),
            "sessions": _int(receipt.get("sessions")),
            "reused": {key: _int(reused.get(key))
                       for key in ("from", "turns", "tasks", "sessions")} if reused else None})
    except Exception:  # noqa: BLE001 - one damaged attempt never blanks the session page
        logger.warning("Orchestrate step %s attempt %s could not be read", step, number,
                       exc_info=True)
        out["unreadable"] = True
    return out


#: A task record's status as the page's state words; anything else is ``unknown``.
_TASK_STATE = {"done": "completed", "failed": "failed", "quota": "paused", "running": "running",
               "waiting": "queued", "unfinished": "cancelled"}
TASK_STATES_MAX = 200


def task_states(flow_dir: Path, step: str, attempt: int, *, running: bool) -> list[str]:
    """The state of every task one orchestrate attempt has been given, in order, for the
    strip on Home (#1269): the rules of :func:`_rounds` without its texts. ``[]`` for a step
    of another kind, or when nothing is recorded or readable."""
    from garuda.flows import orchestrate
    from garuda.flows.delegate import progress_path, read_progress

    try:
        rows = read_progress(progress_path(flow_dir, step, attempt))
        if not any(row.get("event") == "start" and isinstance(row.get("orchestrate"), dict)
                   for row in rows):
            return []
        copies = {row.get("label") for row in rows if row.get("event") == "copy"
                  and isinstance(row.get("label"), str)}
        out = []
        for _turn, seen in sorted(orchestrate._turns(rows).items()):
            if seen["lead"].get("decision") != "tasks":
                continue
            for task in seen["lead"].get("tasks") or []:
                if not isinstance(task, dict):
                    continue
                row = seen["tasks"].get(task.get("id"))
                status = row.get("status") if row is not None else \
                    "unfinished" if not running else \
                    "running" if task.get("id") in copies else "waiting"
                out.append(_TASK_STATE.get(status, "unknown"))
        return out[:TASK_STATES_MAX]
    except Exception:  # noqa: BLE001 - a damaged record draws the step without its tasks
        return []


def add_view(store, row: dict) -> dict:
    """``row`` (the read model's session) with ``flow.orchestrate`` when the flow has one."""
    flow = row.get("flow")
    if not isinstance(flow, dict):
        return row
    live = flow.get("in_flight") if isinstance(flow.get("in_flight"), dict) else None
    try:
        flow_dir = Path(store.session_dir(row["session_id"])) / "flow"
    except (OSError, ValueError, KeyError):
        return row
    texts = _Texts(flow_dir)
    steps = []
    for step in flow.get("steps") or []:
        found = {attempt["attempt"]: attempt for attempt in step["attempts"]
                 if attempt.get("kind") == "orchestrate"}
        if live and live.get("step") == step["id"] and type(live.get("attempt")) is int \
                and all(a["attempt"] != live["attempt"] for a in step["attempts"]):
            found[live["attempt"]] = None
        attempts = [_attempt(flow_dir, texts, step["id"], number, found[number], live)
                    for number in sorted(found, reverse=True)[:ATTEMPTS_MAX]]
        attempts = [attempt for attempt in attempts if attempt is not None]
        if attempts:
            steps.append({"step": step["id"], "attempts": attempts,
                          "attempts_total": len(found) if len(found) > ATTEMPTS_MAX
                          else len(attempts)})
    if steps:
        flow["orchestrate"] = steps
    return row
