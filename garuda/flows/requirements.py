"""The combined requirements table of a parallel review group (#1174).

Each member of a parallel group may write a requirements ledger (#988), the
lines ``- R1 met|unmet|unverified: the requirement; the evidence`` after a
``requirements:`` header: in a ``review`` block (:data:`garuda.flows.review.FORMAT`)
or at the start of a ``findings`` block (:data:`garuda.flows.artifacts.FINDINGS_LEDGER`).
After the group, Garuda reads each member's stored, redacted artifact and builds
one table itself (:func:`combine`); no agent writes it.

**Which ids mean the same requirement.** A row joins the members' entries by
requirement id, so the ids must be shared:

- ``basis: plan``: the group reads a ``plan`` whose ``requirements:`` section
  numbers R1, R2, ... (:func:`plan_ids`). Members are told to use those ids,
  and the rows are exactly the plan's ids, in its order. An id a member gives
  that the plan does not number is kept apart under ``unknown`` and never
  merged into a row.
- ``basis: independent``: no plan, or a plan without numbered requirements.
  Each member chose its own ids from the task, so one id may name different
  requirements in different ledgers. The rows are the union of the ids, and
  the table, ``flow show``, the dashboard and the fact all say so.

Each row has the status each member gave it (``missing`` when that member did
not list it), each member's requirement text (cut to :data:`TEXT_CHARS`,
already redacted when stored), and a combined status by the strictest rule:
``unmet`` over ``unverified`` over ``met``, ``missing`` counting as
``unverified``. A member that lists an id twice keeps its strictest status.
The table binds the digest of every artifact it was read from (``sources``,
and the plan's under ``plan``) and its own digest over everything else
(:func:`verify`), and is stored in the group's receipt as ``requirements``. A
group where no member wrote a ledger has no table.

A later step that reads the group's ``findings`` or ``review`` gets the table
as a ``[garuda]`` fact (:func:`fact`), apart from the fenced agent text; it
holds requirement ids, the fixed statuses and role names, never ledger text.

The optional gate (``requirements_gate: true``, only on a group that reads a
``plan``) stops the flow after the group with :data:`GATE_STOP` when a plan
requirement's combined status is ``unmet``. It runs only on ``basis: plan``:
with no numbered plan requirement or no ledger it records ``not_run`` with
the reason and never stops. ``garuda flow resume`` runs the group again.
"""

from __future__ import annotations

import hashlib
import json
import re

from garuda.flows import review as rv

VERSION = 2
#: The gate's stop code: a plan requirement is unmet.
GATE_STOP = "flow.requirements_unmet"
#: The artifact types whose ledgers are read, in order of preference.
LEDGER_TYPES = ("review", "findings")
#: A member's requirement text kept in the table.
TEXT_CHARS = 80
#: Strictness, highest first; ``missing`` counts as ``unverified``.
_RANK = {"unmet": 2, "unverified": 1, "missing": 1, "met": 0}
_HEADER = re.compile(r"^[#*\s]*requirements\s*:\**\s*(.*)$", re.IGNORECASE)
#: A plan's requirement line: ``- R1 ...``, ``R1. ...``, ``1. **R1**: ...``.
_PLAN_ID = re.compile(r"^(?:[-*+]\s*|\d{1,3}[.)]\s*)?[*_`\s]*(" + rv._ID + r")(?![A-Za-z0-9_])", re.IGNORECASE)
#: Another section's header (``uncertainties:``, ``## Steps``) ends the plan's list.
_SECTION = re.compile(r"^(?:#{1,6}\s*\S.*|[*_]*[A-Za-z][A-Za-z /-]{0,40}:[*_]*)$")


def _strictest(statuses) -> str:
    worst = max(statuses, key=lambda s: _RANK[s])
    return "unverified" if worst == "missing" else worst


def _clip(text: str) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= TEXT_CHARS else text[:TEXT_CHARS - 1] + "…"


def plan_ids(text: str) -> list[str]:
    """The requirement ids a plan numbers in its ``requirements:`` section, in order."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if _HEADER.match(line)), None)
    if start is None:
        return []
    ids: list[str] = []
    for line in lines[start + 1:]:
        match = _PLAN_ID.match(line)
        if match is None:
            if ids and _SECTION.match(line):
                break
            continue
        rid = rv.canonical_id(match.group(1))
        if rid not in ids:
            ids.append(rid)
    return ids[:rv.MAX_REQUIREMENTS]


def _scan(text: str) -> list[tuple[str, str, str]] | None:
    """The first ``requirements:`` section of free text, or ``None`` without one."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if _HEADER.match(line)), None)
    if start is None:
        return None
    inline = _HEADER.match(lines[start]).group(1).strip()
    if inline and inline != "[]" and not rv._NO_FINDINGS.match(inline):
        return None  # "requirements: the task asks for ..." is prose, not a ledger
    found: list[tuple[str, str, str]] = []
    for line in lines[start + 1:]:
        entry = rv._ledger_line(line)
        if entry is None:
            if rv._NO_FINDINGS.match(line):
                continue
            break
        if len(found) >= rv.MAX_REQUIREMENTS:
            break
        found.append(entry)
    return found


def ledger(text: str, kind: str) -> list[tuple[str, str, str]] | None:
    """``[(id, status, text)]`` from one artifact's ledger, or ``None`` without one.

    A ``review`` is parsed as the review loop parses it (either format); a
    ``findings`` block, or a review that does not parse, is scanned for its first
    ``requirements:`` section. Ids are upper-case.
    """
    if kind == "review":
        try:
            parsed = rv.parse(text)
        except rv.ReviewInvalid:
            parsed = None
        if parsed is not None and parsed.requirements:
            return list(parsed.requirements)
    if (text or "").lstrip().startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "requirements" in data:
                return rv._structured_requirements(data["requirements"])
        except (ValueError, rv.ReviewInvalid):
            return None
        return None
    return _scan(text)


def _id_key(rid: str) -> tuple[int, str, str]:
    """Sort key: ``R3`` < ``R3a`` < ``R4``; an odd id sorts last instead of raising."""
    match = re.match(r"R(\d+)([a-z]?)$", rid)
    if match is None:
        return 10**9, "", rid
    return int(match.group(1)), match.group(2), rid


def _digest(body: dict) -> str:
    data = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(data.encode()).hexdigest()


def combine(members: list[tuple[str, dict | None, list | None]],
            plan: dict | None = None) -> dict | None:
    """The table for ``members`` (``(role, source ref or None, ledger or None)``, in
    group order), or ``None`` when no member wrote a ledger.

    ``plan`` is ``{"sources": [{"step", "digest"}], "ids": [...]}`` when the group
    reads a plan; with ids, they are the rows (``basis: plan``).
    """
    if all(entries is None for _, _, entries in members):
        return None
    roles = [role for role, _, _ in members]
    per: dict[str, dict[str, tuple[str, str]]] = {}
    for role, _, entries in members:
        mine: dict[str, tuple[str, str]] = {}
        for rid, status, text in entries or []:
            if rid in mine:
                status = _strictest([mine[rid][0], status])
                text = mine[rid][1]
            mine[rid] = (status, _clip(text))
        per[role] = mine
    basis = "plan" if plan and plan.get("ids") else "independent"
    if basis == "plan":
        ids = list(plan["ids"])
    else:
        ids = sorted({rid for mine in per.values() for rid in mine}, key=_id_key)
    rows = []
    for rid in ids:
        statuses = {role: per[role].get(rid, ("missing", ""))[0] for role in roles}
        rows.append({"id": rid, "statuses": statuses,
                     "texts": {role: per[role][rid][1] for role in roles if rid in per[role]},
                     "combined": _strictest(statuses.values()),
                     "agree": len(set(statuses.values())) == 1})
    unknown = ([{"role": role, "id": rid, "status": status, "text": text}
                for role in roles for rid, (status, text) in sorted(
                    per[role].items(), key=lambda item: _id_key(item[0]))
                if rid not in ids] if basis == "plan" else [])
    counts = {status: sum(row["combined"] == status for row in rows)
              for status in rv.REQUIREMENT_STATUSES}
    body = {"version": VERSION, "basis": basis, "reviewers": roles,
            "sources": [{"role": role,
                         "type": ref.get("type") if ref else None,
                         "digest": ref.get("digest") if ref else None,
                         "ledger": entries is not None}
                        for role, ref, entries in members],
            **({"plan": {"sources": plan.get("sources", []), "ids": list(plan.get("ids", []))}}
               if plan else {}),
            "rows": rows, "unknown": unknown, "counts": counts}
    return {**body, "digest": _digest(body)}


def verify(table) -> bool:
    """Whether ``table`` is a table as :func:`combine` wrote it, digest included."""
    if not isinstance(table, dict) or table.get("version") != VERSION:
        return False
    body = {key: value for key, value in table.items() if key != "digest"}
    return table.get("digest") == _digest(body)


def unmet(table: dict) -> list[str]:
    return [row["id"] for row in table["rows"] if row["combined"] == "unmet"]


def gate(table: dict | None, plan: dict | None) -> tuple[str, str | None]:
    """``(result, reason)``: ``stopped``, ``passed`` or ``not_run`` (with why)."""
    if not plan or not plan.get("ids"):
        return "not_run", "the plan numbers no requirements (R1, R2, ...), so the ids are not shared"
    if table is None:
        return "not_run", "no reviewer wrote a requirements ledger"
    return ("stopped" if unmet(table) else "passed"), None


def _row_text(row: dict) -> str:
    return ", ".join(f"{role} {status}" for role, status in row["statuses"].items())


def gate_message(step: str, table: dict, flow_session: str) -> str:
    rows = [row for row in table["rows"] if row["combined"] == "unmet"]
    shown = "; ".join(f"{row['id']} ({_row_text(row)})" for row in rows[:10])
    more = f"; and {len(rows) - 10} more" if len(rows) > 10 else ""
    return (f"requirements_gate: {len(rows)} plan requirement(s) unmet after group {step}: "
            f"{shown}{more}. Fix the workspace, then `garuda flow resume {flow_session}` "
            "runs the group again")


def _basis_text(table: dict) -> str:
    if table.get("basis") == "plan":
        steps = ", ".join(s.get("step") or "?" for s in table["plan"]["sources"])
        return f"ids from the plan (step {steps})"
    return ("ids chosen independently by each reviewer: the same id may name different "
            "requirements")


def fact(step: str, table: dict) -> str:
    """The table as a ``[garuda]`` fact for a later step's prompt (no ledger text)."""
    counts = table["counts"]
    if table.get("basis") == "plan":
        basis = ("The rows are the plan's requirement ids; an id a reviewer gave that the plan "
                 "does not number is listed apart and not combined.")
    else:
        basis = ("There was no numbered plan: each reviewer chose its own ids from the task, so "
                 "the same id may name different requirements in different reviewers' ledgers. "
                 "Compare the requirement text in their fenced findings before relying on a row.")
    lines = [f"[garuda] Requirements across the parallel reviewers of step `{step}`, combined "
             "by Garuda from their ledgers (not written by an agent). The combined status is the "
             "strictest: unmet over unverified over met; a requirement a reviewer did not list "
             f"counts as unverified for that reviewer (shown as missing). {basis} "
             f"{counts['met']} met, {counts['unmet']} unmet, {counts['unverified']} unverified:"]
    for row in table["rows"]:
        lines.append(f"[garuda] - {row['id']}: {row['combined']} ({_row_text(row)})"
                     + ("" if row["agree"] else "; the reviewers disagree"))
    if not table["rows"]:
        lines.append("[garuda] - no requirement was listed")
    for entry in table.get("unknown") or []:
        lines.append(f"[garuda] - {entry['role']} listed {entry['id']}, which the plan does not "
                     f"number: {entry['status']} (not combined)")
    return "\n".join(lines)


def show_lines(receipt: dict) -> list[str]:
    """``garuda flow show``'s lines for a group receipt's table and gate."""
    table = receipt.get("requirements")
    gate_result = receipt.get("requirements_gate")
    gate_text = (f"; gate {gate_result}" if isinstance(gate_result, str) else "") + (
        f" ({receipt['requirements_gate_reason']})"
        if isinstance(receipt.get("requirements_gate_reason"), str) else "")
    if not isinstance(table, dict):
        return [f"requirements: no ledger{gate_text}"] if gate_text else []
    if not verify(table):
        return ["requirements: the recorded table does not match its digest; not shown"]
    counts = table["counts"]
    out = [f"requirements (combined from {len(table['reviewers'])} reviewers' ledgers, "
           f"strictest wins; {_basis_text(table)}): {counts['met']} met, {counts['unmet']} "
           f"unmet, {counts['unverified']} unverified{gate_text}"]
    without = [s["role"] for s in table["sources"] if not s["ledger"]]
    if without:
        out.append(f"  no ledger from: {', '.join(without)}")
    width = max([len(row["id"]) for row in table["rows"]] + [2])
    for row in table["rows"]:
        cells = ", ".join(f"{role} {status}"
                          + (f" \"{row['texts'][role]}\"" if row.get("texts", {}).get(role) else "")
                          for role, status in row["statuses"].items())
        out.append(f"  {row['id']:<{width}}  {row['combined']:<10}  {cells}"
                   + ("" if row["agree"] else "  (disagree)"))
    for entry in table.get("unknown") or []:
        out.append(f"  unknown id: {entry['role']} {entry['id']} {entry['status']}"
                   + (f" \"{entry['text']}\"" if entry.get("text") else "")
                   + " (not in the plan; not combined)")
    return out


def attempt_view(receipt: dict) -> dict | None:
    """The table as ``flow show --json``, ``flow export`` and the dashboard show it,
    with ``verified`` (its digest matches) and the gate's result and reason."""
    table = receipt.get("requirements")
    gate_result = receipt.get("requirements_gate")
    gate_result = gate_result if gate_result in ("passed", "stopped", "not_run") else None
    reason = receipt.get("requirements_gate_reason")
    if not isinstance(table, dict):
        return ({"rows": [], "verified": True, "gate": gate_result, "gate_reason": reason,
                 "ledgers": False} if gate_result else None)
    return {**table, "verified": verify(table), "gate": gate_result,
            "gate_reason": reason if isinstance(reason, str) else None}
