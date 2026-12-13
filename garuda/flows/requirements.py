"""The combined requirements table of a parallel review group (#1174).

Each member of a parallel group may write a requirements ledger (#988), the
lines ``- R1 met|unmet|unverified: the requirement; the evidence`` after a
``requirements:`` header: in a ``review`` block (:data:`garuda.flows.review.FORMAT`)
or at the start of a ``findings`` block (:data:`garuda.flows.artifacts.FINDINGS_LEDGER`).
After the group, Garuda reads each member's stored, redacted artifact and builds
one table itself (:func:`combine`); no agent writes it:

- one row per requirement id any member listed, in id order;
- the status each member gave it, or ``missing`` when that member's ledger does
  not list it or the member wrote no ledger;
- the combined status, by the strictest rule: ``unmet`` over ``unverified``
  over ``met``, a ``missing`` status counting as ``unverified``;
- ``agree``: whether every member gave the same status.

A member that lists an id twice keeps its strictest status. The table binds the
digest of every artifact it was read from (``sources``) and its own digest over
everything else (:func:`verify`), and is stored in the group's receipt as
``requirements``. A group where no member wrote a ledger has no table, and
nothing about it changes.

A later step that reads the group's ``findings`` or ``review`` gets the table
as a ``[garuda]`` fact (:func:`fact`), apart from the fenced agent text; it
holds only requirement ids, the fixed statuses and role names, never the
ledgers' evidence text.

The optional gate (``requirements_gate: true`` on the group, off unless set)
stops the flow after the group with :data:`GATE_STOP` when any combined status
is ``unmet``. The stopped attempt keeps its table; ``garuda flow resume`` runs
the group again, on the workspace as it is then.
"""

from __future__ import annotations

import hashlib
import json
import re

from garuda.flows import review as rv

VERSION = 1
#: The gate's stop code: a combined requirement is unmet.
GATE_STOP = "flow.requirements_unmet"
#: The artifact types whose ledgers are read, in order of preference.
LEDGER_TYPES = ("review", "findings")
#: Strictness, highest first; ``missing`` counts as ``unverified``.
_RANK = {"unmet": 2, "unverified": 1, "missing": 1, "met": 0}
_HEADER = re.compile(r"^[#*\s]*requirements\s*:\**\s*(.*)$", re.IGNORECASE)


def _strictest(statuses) -> str:
    worst = max(statuses, key=lambda s: _RANK[s])
    return "unverified" if worst == "missing" else worst


def _scan(text: str) -> list[tuple[str, str]] | None:
    """The first ``requirements:`` section of free text, or ``None`` without one."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    start = next((i for i, line in enumerate(lines) if _HEADER.match(line)), None)
    if start is None:
        return None
    inline = _HEADER.match(lines[start]).group(1).strip()
    if inline and inline != "[]" and not rv._NO_FINDINGS.match(inline):
        return None  # "requirements: the task asks for ..." is prose, not a ledger
    found: list[tuple[str, str]] = []
    for line in lines[start + 1:]:
        entry = rv._ledger_line(line)
        if entry is None:
            if rv._NO_FINDINGS.match(line):
                continue
            break
        if len(found) >= rv.MAX_REQUIREMENTS:
            break
        found.append((entry[0], entry[1]))
    return found


def ledger(text: str, kind: str) -> list[tuple[str, str]] | None:
    """``[(id, status)]`` from one artifact's ledger, or ``None`` when it has none.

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
            return [(rid, status) for rid, status, _ in parsed.requirements]
    if (text or "").lstrip().startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "requirements" in data:
                return [(rid, status) for rid, status, _ in
                        rv._structured_requirements(data["requirements"])]
        except (ValueError, rv.ReviewInvalid):
            return None
        return None
    return _scan(text)


def _id_key(rid: str) -> tuple[int, str]:
    return int(rid[1:]), rid


def _digest(body: dict) -> str:
    data = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(data.encode()).hexdigest()


def combine(members: list[tuple[str, dict | None, list[tuple[str, str]] | None]]) -> dict | None:
    """The table for ``members`` (``(role, source ref or None, ledger or None)``,
    in group order), or ``None`` when no member wrote a ledger."""
    if all(entries is None for _, _, entries in members):
        return None
    roles = [role for role, _, _ in members]
    per: dict[str, dict[str, str]] = {}
    for role, _, entries in members:
        mine: dict[str, str] = {}
        for rid, status in entries or []:
            mine[rid] = status if rid not in mine else _strictest([mine[rid], status])
        per[role] = mine
    ids = sorted({rid for mine in per.values() for rid in mine}, key=_id_key)
    rows = []
    for rid in ids:
        statuses = {role: per[role].get(rid, "missing") for role in roles}
        rows.append({"id": rid, "statuses": statuses,
                     "combined": _strictest(statuses.values()),
                     "agree": len(set(statuses.values())) == 1})
    counts = {status: sum(row["combined"] == status for row in rows)
              for status in rv.REQUIREMENT_STATUSES}
    body = {"version": VERSION, "reviewers": roles,
            "sources": [{"role": role,
                         "type": ref.get("type") if ref else None,
                         "digest": ref.get("digest") if ref else None,
                         "ledger": entries is not None}
                        for role, ref, entries in members],
            "rows": rows, "counts": counts}
    return {**body, "digest": _digest(body)}


def verify(table) -> bool:
    """Whether ``table`` is a table as :func:`combine` wrote it, digest included."""
    if not isinstance(table, dict) or table.get("version") != VERSION:
        return False
    body = {key: value for key, value in table.items() if key != "digest"}
    return table.get("digest") == _digest(body)


def unmet(table: dict) -> list[str]:
    return [row["id"] for row in table["rows"] if row["combined"] == "unmet"]


def _row_text(row: dict) -> str:
    return ", ".join(f"{role} {status}" for role, status in row["statuses"].items())


def gate_message(step: str, table: dict, flow_session: str) -> str:
    rows = [row for row in table["rows"] if row["combined"] == "unmet"]
    shown = "; ".join(f"{row['id']} ({_row_text(row)})" for row in rows[:10])
    more = f"; and {len(rows) - 10} more" if len(rows) > 10 else ""
    return (f"requirements_gate: {len(rows)} requirement(s) unmet after group {step}: "
            f"{shown}{more}. Fix the workspace, then `garuda flow resume {flow_session}` "
            "runs the group again")


def fact(step: str, table: dict) -> str:
    """The table as a ``[garuda]`` fact for a later step's prompt."""
    counts = table["counts"]
    lines = [f"[garuda] Requirements across the parallel reviewers of step `{step}`, combined "
             "by Garuda from their ledgers (not written by an agent). The combined status is the "
             "strictest: unmet over unverified over met; a requirement a reviewer did not list "
             "counts as unverified for that reviewer (shown as missing). "
             f"{counts['met']} met, {counts['unmet']} unmet, {counts['unverified']} unverified:"]
    for row in table["rows"]:
        lines.append(f"[garuda] - {row['id']}: {row['combined']} ({_row_text(row)})"
                     + ("" if row["agree"] else "; the reviewers disagree"))
    if not table["rows"]:
        lines.append("[garuda] - no requirement was listed")
    return "\n".join(lines)


def show_lines(receipt: dict) -> list[str]:
    """``garuda flow show``'s lines for a group receipt's table; none without one."""
    table = receipt.get("requirements")
    if not isinstance(table, dict):
        return []
    if not verify(table):
        return ["requirements: the recorded table does not match its digest; not shown"]
    counts = table["counts"]
    gate = receipt.get("requirements_gate")
    out = [f"requirements (combined from {len(table['reviewers'])} reviewers' ledgers, "
           f"strictest wins): {counts['met']} met, {counts['unmet']} unmet, "
           f"{counts['unverified']} unverified"
           + (f"; gate {gate}" if isinstance(gate, str) else "")]
    without = [s["role"] for s in table["sources"] if not s["ledger"]]
    if without:
        out.append(f"  no ledger from: {', '.join(without)}")
    width = max([len(row["id"]) for row in table["rows"]] + [2])
    for row in table["rows"]:
        out.append(f"  {row['id']:<{width}}  {row['combined']:<10}  {_row_text(row)}"
                   + ("" if row["agree"] else "  (disagree)"))
    return out


def attempt_view(receipt: dict) -> dict | None:
    """The table as ``flow show --json``, ``flow export`` and the dashboard show it,
    with ``verified`` (its digest matches) and the gate's result; ``None`` without one."""
    table = receipt.get("requirements")
    if not isinstance(table, dict):
        return None
    gate = receipt.get("requirements_gate")
    return {**table, "verified": verify(table),
            "gate": gate if gate in ("passed", "stopped") else None}
