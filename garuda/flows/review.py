"""Review mechanics and independence (plan task C.7, #158).

A reviewed step names its reviewer — the flow's terminal step — with
``review: {by: reviewer, max_rounds: N}``. The reviewer's ``review`` artifact
is a bounded block::

    verdict: approve        # or: changes
    findings:
    - [major] the retry loop never ends
    - [nit] a typo in the docstring

With nothing to report the ``findings:`` section stays empty. An approval
that marks "no findings" in a common way instead (``- none.``, ``No
findings``, ``findings: none``) parses as no findings (#761); ``verdict:
changes`` still needs at least one real finding (or an unmet requirement), and a "none" line never sits
beside findings. Invalid output stops the flow; a checked flow stopped that
way resumes by running the reviewer again on the same candidate. A ``blocker`` or ``major`` finding requests
changes even under ``verdict: approve``. On changes, only the reviewed step
runs again — with the findings as its input — and then the reviewer;
``max_rounds: 2`` means at most three coder/reviewer pairs. The flow ends
``review_approved`` or ``review_changes_requested``: a review is never
verification.

A reviewer may instead return a structured review (version 2): one JSON
object ``{"version": 2, "verdict": ..., "findings": [...]}`` whose findings
each name a severity, a workspace-relative path with an optional line range, a
message, the evidence it rests on and how to verify a fix (``confidence`` is an
optional, uncalibrated assertion). It is validated strictly; anything invalid
stops the flow exactly like an invalid line review and never approves.

A review may carry a **requirements ledger** before its findings (#988)::

    requirements:
    - R1 met: writes out.csv; ran ./check.sh, exit 0
    - R2 unmet: rows past the due date are kept; 5 late orders in plan.csv

Each line is ``- <id> met|unmet|unverified: <the requirement; the evidence>``;
Ids are ``R`` and 1-3 digits with an optional single lowercase letter for a
sub-requirement (``R3a``, its own id; ``R3A`` and ``R3ab`` are refused).
``- R1: met - ...``, ``- R1 [met] ...`` and a status given last (``- R1 the
endpoint is missing, unmet``) read the same, and a ``- none`` line is skipped.
The structured form takes ``"requirements": [{"id", "status", "evidence"}]``
and an optional ``"requirement"`` id on a finding. ``verdict: changes`` with an
unmet requirement needs no other finding.

The **gate** (``review.gate``, default ``strict``) derives severity from
explicit signals instead of trusting the label (:func:`gate`): a requirement
the ledger marks ``unmet``, and a minor or nit finding that cites one or itself
states that a check fails or a stated requirement is not met
(:func:`blocking_reason`; a structured finding's ``verification`` is not read).
Such a finding is raised to major, an unmet requirement no finding cites
becomes a major finding, each saying what blocked it, and ``approve`` becomes
``changes``. An ``unverified`` requirement does not block. The gate only ever
turns an approval into changes. ``gate: labels`` keeps the stated labels (only
blocker or major blocks).

Independence (on unless ``independent: false``): the reviewer's actual
runtime and model must differ from the reviewed role's, from every fallback
it could have run as, and from every role it consulted.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field

SEVERITIES = ("blocker", "major", "minor", "nit")
MAX_FINDINGS = 50
MAX_FINDING_CHARS = 500
#: How a reviewer is asked to write its block; :func:`parse` accepts nothing else.
FORMAT = (
    "The review block holds only plain lines, no Markdown: first `verdict: approve` "
    "or `verdict: changes`, then `requirements:` with one line per requirement the task "
    "states, as `- R1 met|unmet|unverified: the requirement; your evidence` (ids are R1, R2, ...; a "
    "sub-requirement takes one lowercase letter, R3a), then "
    "`findings:`, then one finding per line as "
    f"`- [{'|'.join(SEVERITIES)}] what is wrong and where`. "
    "Take the requirements from the task text yourself (a plan's list is only a "
    "cross-check) and check each against the workspace, never against values a plan or "
    "patch expects; an open uncertainty about one leaves it unverified, not met. "
    "To approve with no findings, write `verdict: approve` and `findings:` with "
    "nothing after it (no `- none` line). "
    "`verdict: changes` needs at least one finding; a blocker or major finding "
    "requests changes. A finding about an unmet requirement or a failing check is "
    "major or blocker whatever its likely impact, and Garuda treats it so; minor and nit "
    "are for what affects no requirement. Each blocker or major finding names the "
    "requirement or check, what fails, and the expected result.")
_FINDING = re.compile(r"^-\s*\[(blocker|major|minor|nit)\]\s*(.+)$")
#: A line that says "no findings" (#761): ``none``, ``- none.``, ``No findings``,
#: ``n/a``, optionally followed by punctuation and a remark. ``None of ...`` is
#: not one.
_NO_FINDINGS = re.compile(
    r"^(?:-\s*)?(?:none|no findings?|no issues?(?: found)?|nothing(?: to report)?|n/a)"
    r"(?:\s*[.:;,!)\u2013\u2014-].*)?$", re.IGNORECASE)
#: A requirements-ledger line (#988): ``- R1 met: text``, also ``- R1: met - text``,
#: ``- R1 [met] text`` or ``* **R1** (met) text``; the status is a whole word.
#: A requirement id (#1191): ``R`` and 1-3 digits, optionally one lowercase letter for
#: a sub-requirement (``R3a``), which is an id of its own. The inline ``(?-i:)`` keeps
#: the suffix lowercase under ``re.IGNORECASE``; ``R3A`` and ``R3ab`` are no id.
_ID = r"R\d{1,3}(?:(?-i:[a-z])(?![A-Za-z0-9_]))?"
_LEDGER_ID = rf"^[-*]\s*\**\s*({_ID})\s*\**\s*[:.)\u2013\u2014-]?\s*"


def canonical_id(rid: str) -> str:
    """``R3A``-style input in the id's canonical form: ``R`` and digits, lowercase suffix."""
    rid = rid.strip()
    return "R" + rid[1:].lower()
_REQUIREMENT = re.compile(
    _LEDGER_ID + r"[\[(*]*\s*(met|unmet|unverified)\b\s*[\])*]*\s*[:;,.\u2013\u2014-]?\s*(.*)$",
    re.IGNORECASE)
#: The status last instead: ``- R1 metrics endpoint missing, unmet``.
_REQUIREMENT_LAST = re.compile(
    rf"^[-*]\s*\**\s*({_ID})(?![A-Za-z0-9_])\s*\**\s*[:.)\u2013\u2014-]?\s*" + r"(.+?)\s*[:;,.(\[\u2013\u2014-]\s*\**(met|unmet|unverified)\**\s*[\])]?\s*\.?$",
    re.IGNORECASE)
REQUIREMENT_STATUSES = ("met", "unmet", "unverified")
MAX_REQUIREMENTS = 50
#: ``review.gate`` values (#988): ``strict`` derives severity (:func:`gate`),
#: ``labels`` trusts the stated labels.
GATES = ("strict", "labels")
DEFAULT_GATE = "strict"
_CITE = re.compile(r"\bR(\d{1,3}[a-z]?)\b")
# The strict gate reads only statements, never topics (#988): "the speed test fails"
# blocks, while "no test covers the failure path", "add a test that fails on empty
# input" or "the message when validation fails is terse" do not.
_CHECK_NOUN = (r"(?:tests?|test_\w+|checks?|builds?|(?:test )?suites?|ci|lint(?:er)?|grader|"
               r"assert(?:ion)?s?|pytest)")
_FAILED = (r"(?:fails|failed|is failing|are failing|still fails|keeps failing|does not pass|"
           r"doesn't pass|did not pass|didn't pass|errors out|crashes|crashed|"
           r"exits? non-?zero|exited non-?zero|exited with (?:code|status) [1-9]\d*)")
_REQ_NOUN = r"(?:requirements?|R\d{1,3}[a-z]?|acceptance criteri(?:on|a))"
_NOT_MET = (r"(?:is not met|are not met|was not met|not met|unmet|is not satisfied|"
            r"are not satisfied|not satisfied|is violated|are violated|is not implemented)")
_BREAKS = (r"(?:violates|violated|does not meet|doesn't meet|did not meet|does not satisfy|"
           r"doesn't satisfy|did not satisfy|fails|breaks)")
_GAP = r"(?P<gap>(?:\s+(?:[^\s.;:!?,]|\.(?=\S))+){0,4}?)"
#: A finding that states a failing check or an unmet stated requirement.
_STATED = [
    (re.compile(rf"\b(?P<noun>{_CHECK_NOUN}){_GAP}\s+(?P<word>{_FAILED})(?!\w)", re.I),
     "a failing check"),
    (re.compile(rf"\b(?P<word>failing|failed)\s+(?P<noun>{_CHECK_NOUN})\b", re.I),
     "a failing check"),
    (re.compile(rf"\b(?P<noun>{_REQ_NOUN}){_GAP}\s+(?P<word>{_NOT_MET})\b", re.I),
     "an unmet requirement"),
    (re.compile(rf"\b(?P<word>{_BREAKS})\s+(?:(?:the|a|an|its|this|task's|stated)\s+)*"
                rf"(?P<noun>{_REQ_NOUN})\b", re.I),
     "an unmet requirement"),
]
#: Words inside the statement that make it hypothetical, negated or a suggestion.
_HEDGE_GAP = frozenset("that which who would could might may should will can not no never "
                       "longer if when unless".split())
#: Words earlier in the clause that do the same: "add a test that fails", "no test fails".
_HEDGE_CLAUSE = re.compile(
    r"\b(?:add|adding|write|writing|need|needs|needed|missing|lacks?|lacking|no|not|none|"
    r"nothing|never|without|consider|suggest|maybe|perhaps|if|when|whenever|unless|once|until|"
    r"could|would|should|might|may|ensure)\b", re.I)
STRUCTURED_VERSION = 2
MAX_REVIEW_BYTES = 64 * 1024
_STRUCTURED_FIELDS = {"severity", "path", "lines", "message", "evidence", "verification",
                      "confidence", "requirement"}
#: The structured alternative :func:`parse` accepts. It is no longer offered in
#: prompts (#821): reviewers are told :data:`FORMAT` only.
STRUCTURED_FORMAT = (
    "Or return one JSON object instead: {\"version\": 2, \"verdict\": \"approve\"|\"changes\", "
    "\"findings\": [{\"severity\": \"blocker|major|minor|nit\", \"path\": \"relative/file\", "
    "\"lines\": [start, end] or null, \"message\": \"...\", \"evidence\": \"what shows it\", "
    "\"verification\": \"how to check a fix\", \"confidence\": \"low|medium|high\" (optional), "
    "\"requirement\": \"R1\" (optional)}], \"requirements\": [{\"id\": \"R1\", "
    "\"status\": \"met|unmet|unverified\", \"evidence\": \"...\"}] (optional)}.")


class ReviewInvalid(Exception):
    pass


@dataclass
class Review:
    verdict: str  # approve | changes
    findings: list[tuple[str, str]] = field(default_factory=list)
    # Version 2 only: the validated finding objects behind ``findings``.
    structured: list[dict] | None = None
    #: The requirements ledger: ``(id, status, text)``, ids upper-case (#988).
    requirements: list[tuple[str, str, str]] = field(default_factory=list)
    #: What :func:`gate` changed: ``{"mode", "stated_verdict", "raised", "added"}``;
    #: ``None`` before gating or when it changed nothing.
    gated: dict | None = None

    @property
    def approved(self) -> bool:
        return self.verdict == "approve" and not any(
            s in ("blocker", "major") for s, _ in self.findings)

    def findings_text(self) -> str:
        return "\n".join(f"- [{s}] {t}" for s, t in self.findings)


def _cited(number: str) -> str:
    """The id a ``_CITE`` match names: digits as an int, any suffix kept."""
    digits = number.rstrip("abcdefghijklmnopqrstuvwxyz")
    return f"R{int(digits)}{number[len(digits):]}"


def _ledger_line(line: str) -> tuple[str, str, str] | None:
    """``(id, status, text)`` from one ledger line, else ``None``."""
    match = _REQUIREMENT.match(line)
    if match:
        rid, status, text = match.groups()
    else:
        match = _REQUIREMENT_LAST.match(line)
        if not match:
            return None
        rid, text, status = match.groups()
    return canonical_id(rid), status.lower(), text.strip()[:MAX_FINDING_CHARS]


def _requirements(lines: list[str]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """A leading ``requirements:`` section, and the lines after it.

    A "none" line in it (``- none``, ``n/a``) is skipped, so a reviewer that
    ends its ledger that way still parses.
    """
    if not lines or not lines[0].lower().startswith("requirements:"):
        return [], lines
    inline = lines[0].split(":", 1)[1].strip()
    if inline and inline != "[]" and not _NO_FINDINGS.match(inline):
        raise ReviewInvalid(f"not a requirements header: {lines[0][:80]!r}")
    found: list[tuple[str, str, str]] = []
    rest = lines[1:]
    while rest and not rest[0].lower().startswith("findings:") and not _FINDING.match(rest[0]):
        line, rest = rest[0], rest[1:]
        if _NO_FINDINGS.match(line):
            continue
        requirement = _ledger_line(line)
        if requirement is None:
            raise ReviewInvalid(f"not a requirement line: {line[:80]!r}")
        if len(found) >= MAX_REQUIREMENTS:
            raise ReviewInvalid(f"more than {MAX_REQUIREMENTS} requirements")
        found.append(requirement)
    return found, rest


def parse(text: str) -> Review:
    if (text or "").lstrip().startswith("{"):
        return _parse_structured(text)
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    if not lines or not lines[0].startswith("verdict:"):
        raise ReviewInvalid("the review must start with `verdict: approve` or `verdict: changes`")
    verdict = lines[0].split(":", 1)[1].strip().lower()
    if verdict not in ("approve", "changes"):
        raise ReviewInvalid(f"unknown verdict {verdict!r}")
    findings = []
    marked_none = False
    requirements, rest = _requirements(lines[1:])
    if rest and rest[0].lower().startswith("findings:"):
        inline = rest[0].split(":", 1)[1].strip()
        if inline:
            if inline != "[]" and not _NO_FINDINGS.match(inline):
                raise ReviewInvalid(f"not a findings header: {rest[0][:80]!r}")
            marked_none = True
        rest = rest[1:]
    if not requirements:
        # The ledger may also follow the findings.
        cut = next((i for i, line in enumerate(rest)
                    if line.lower().startswith("requirements:")), None)
        if cut is not None:
            requirements, tail = _requirements(rest[cut:])
            if tail:
                raise ReviewInvalid(f"not a requirement line: {tail[0][:80]!r}")
            rest = rest[:cut]
    for line in rest:
        match = _FINDING.match(line)
        if not match:
            if _NO_FINDINGS.match(line):
                marked_none = True
                continue
            raise ReviewInvalid(f"not a finding line: {line[:80]!r}")
        if len(findings) >= MAX_FINDINGS:
            raise ReviewInvalid(f"more than {MAX_FINDINGS} findings")
        findings.append((match.group(1), match.group(2)[:MAX_FINDING_CHARS]))
    if verdict == "changes" and not findings and not _unmet(requirements):
        raise ReviewInvalid("`verdict: changes` needs at least one finding or unmet requirement")
    if marked_none and findings:
        raise ReviewInvalid("a \"no findings\" line cannot stand beside findings")
    return Review(verdict, findings, requirements=requirements)


def _unmet(requirements: list[tuple[str, str, str]]) -> list[str]:
    return [rid for rid, status, _ in requirements if status == "unmet"]


def _hedged(text: str, match: re.Match) -> bool:
    """Whether a matched statement is hypothetical, negated or a suggestion."""
    gap = (match.groupdict().get("gap") or "").lower().split()
    if any(word.strip("()'\"") in _HEDGE_GAP for word in gap):
        return True
    clause = re.split(r"[.;:!?,]\s", text[:match.start()])[-1]
    return bool(_HEDGE_CLAUSE.search(clause))


def blocking_reason(text: str, unmet: frozenset | set = frozenset()) -> str | None:
    """Why a finding's text blocks approval under the strict gate, else ``None``.

    It cites a requirement the ledger marks ``unmet``, or it states that a check
    fails (``the speed test fails``, ``2 failing tests``) or that a stated
    requirement is not met (``R2 is not met``, ``violates the requirement
    that ...``). Topics are not statements: a finding about tests, failure paths
    or the spec that does not say a check failed or a requirement is unmet never
    blocks, nor does a hypothetical, negated or suggested one (``would fail``,
    ``no test fails``, ``add a test that fails on empty input``).
    """
    for number in _CITE.findall(text):
        rid = _cited(number)
        if rid in unmet:
            return f"it cites {rid}, which the requirements ledger marks unmet"
    for pattern, what in _STATED:
        for match in pattern.finditer(text):
            if not _hedged(text, match):
                return f"it states {what} (\"{match.group(0).strip()[:80]}\")"
    return None


def _note(text: str, note: str) -> str:
    """``text`` with the gate's ``note`` appended, within the finding bound."""
    note = f" [review gate: {note}]"
    return text[:max(0, MAX_FINDING_CHARS * 3 - len(note))] + note


def gate(review: Review, mode: str = DEFAULT_GATE) -> Review:
    """``review`` with its severity derived from what it says (#988).

    ``strict`` blocks on explicit signals only: a requirement the ledger marks
    ``unmet``, and a minor or nit finding that :func:`blocking_reason` flags
    (it cites an unmet requirement or states a failing check or an unmet
    requirement). Such a finding is raised to major and an unmet requirement
    no finding cites becomes a major finding, each saying what blocked it, so
    the next build round can act on it; ``approve`` then becomes ``changes``.
    An ``unverified`` requirement does not block: a reviewer that cannot run
    something says so instead of approving blind, and acceptance checks run
    after review. A structured finding is read from its message and evidence,
    never from its ``verification`` (how to check a fix), and its recorded
    severity follows the gate. ``labels`` keeps the stated labels; it only adds
    the unmet requirements as findings to a ``changes`` verdict that has none.
    The gate never weakens a review.
    """
    unmet = _unmet(review.requirements)
    strict = mode == "strict"
    findings, raised = [], []
    structured = [dict(f) for f in review.structured] if review.structured is not None else None
    cited: set[str] = set()
    for index, (severity, text) in enumerate(review.findings):
        if structured is not None:
            item = structured[index]
            scanned = f"{item['message']}\n{item['evidence']}"
            if item.get("requirement"):
                scanned = f"{item['requirement']}: {scanned}"
        else:
            scanned = text
        cited |= {_cited(n) for n in _CITE.findall(scanned)}
        reason = (blocking_reason(scanned, set(unmet))
                  if strict and severity in ("minor", "nit") else None)
        if reason:
            raised.append({"finding": index + 1, "from": severity, "reason": reason})
            text = _note(text, f"raised from {severity} to major because {reason}")
            if structured is not None:
                structured[index].update(severity="major", stated_severity=severity)
            severity = "major"
        findings.append((severity, text))
    if strict or (review.verdict == "changes" and not review.findings):
        added = [rid for rid in unmet if rid not in cited]
    else:
        added = []
    texts = {rid: text for rid, _, text in review.requirements}
    for rid in added:
        findings.append(("major", _note(f"{rid} unmet: {texts[rid]}",
                                        f"the requirements ledger marks {rid} unmet")))
    if not raised and not added:
        return review
    return Review("changes", findings, structured, review.requirements,
                  {"mode": mode, "stated_verdict": review.verdict, "raised": raised,
                   "added": added})


class IdentityUnresolved(Exception):
    """Configured independence lacks trusted canonical runtime evidence."""


def _registry(plan):
    from garuda.runtime.registry import RuntimeRegistry

    # Legacy manually constructed native plans have no alias evidence. Never
    # guess that an unknown reference is a distinct external runtime.
    return getattr(plan, "identity_registry", None) or RuntimeRegistry()


def _identity(registry, spec):
    from garuda.runtime.registry import RegistryError

    try:
        return registry.get(spec.get("harness")).runtime_id, spec.get("model_id")
    except RegistryError as exc:
        raise IdentityUnresolved(f"cannot prove review independence: {exc}") from exc


def identities(config: dict, role: str, plan) -> set[tuple[str, str | None]]:
    """Canonical primary/active, configured fallback and consulted identities."""
    registry = _registry(plan)
    spec = config.get("roles", {}).get(role, {})
    found = {_identity(registry, spec)}
    if plan is not None:
        found.add((plan.runtime_id, plan.model_id))
    for entry in spec.get("fallback", []):
        found.add(_identity(registry, entry))
    for consulted in spec.get("consult", []):
        other = config.get("roles", {}).get(consulted, {})
        found.add(_identity(registry, other))
    return found


def reviewed_role(step: dict) -> str:
    """The role a review reviews: a role step's role, or an editing delegate step's
    lead and worker roles (``"lead, worker"``, #1136), or an orchestrate step's lead
    and agent roles (#1240)."""
    if "role" in step:
        return step["role"]
    if "orchestrate" in step:
        from garuda.flows.orchestrate import step_roles

        return ", ".join(step_roles(step))
    spec = step.get("delegate") or {}
    return ", ".join(dict.fromkeys(r for r in (spec.get("lead"), spec.get("worker")) if r))


def check_independent(config: dict, reviewed: str, reviewed_plan, reviewer: str,
                      reviewer_plan) -> str | None:
    """``None`` when independent, else a collision or unresolved-evidence reason."""
    try:
        mine = (reviewer_plan.runtime_id, reviewer_plan.model_id) if reviewer_plan else (
            _identity(_registry(reviewed_plan), config["roles"][reviewer]))
        theirs = identities(config, reviewed, reviewed_plan)
    except IdentityUnresolved as exc:
        return str(exc)
    if mine in theirs:
        return (f'role "{reviewer}" would run as {mine[0]}'
                + (f" · {mine[1]}" if mine[1] else "")
                + f', the same identity role "{reviewed}" runs, falls back to or consults')
    if reviewer in config.get("roles", {}).get(reviewed, {}).get("consult", []):
        return f'role "{reviewed}" consults role "{reviewer}"'
    return None


MAX_REPORTED_MODELS = 16
_MODEL_SPLIT = re.compile(r"[-._:/@\s]+")
_MODEL_DATE = re.compile(r"^\d{8}$")


def _model_tokens(name) -> list[str]:
    """``name`` as lower-case tokens without a ``[...]`` suffix, dates or ``latest``."""
    text = re.sub(r"\[[^\]]*\]$", "", str(name or "").strip().lower())
    return [t for t in _MODEL_SPLIT.split(text)
            if t and not _MODEL_DATE.match(t) and t != "latest"]


def same_model(a, b) -> bool:
    """Whether model names ``a`` and ``b`` name the same model (#1049).

    The one normalisation rule: compare lower-case tokens split on ``- . _ : / @``,
    with a trailing ``[...]`` suffix, 8-digit dates and ``latest`` dropped. Equal
    token lists match; otherwise the shorter list matches when it is a contiguous
    run of the longer one and has a token with a letter, so an alias (``sonnet``)
    or a provider prefix (``anthropic/…``) equals the full id. It errs toward
    "same": a reported-model match fails closed and an alias is never a mismatch.
    Not transitive; always compare pairwise. Empty names never match.
    """
    x, y = _model_tokens(a), _model_tokens(b)
    if not x or not y:
        return False
    if x == y:
        return True
    short, long = (x, y) if len(x) < len(y) else (y, x)
    if len(short) == len(long) or not any(c.isalpha() for t in short for c in t):
        return False
    return any(long[i:i + len(short)] == short for i in range(len(long) - len(short) + 1))


def reported_models(store, session_id) -> list[str]:
    """The models a session's harness reported (#1049); ``[]`` means unknown.

    The per-segment model of its ``usage_summary`` (from ACP usage updates): the
    models that actually ran. Only a session whose usage updates named no model
    falls back to :func:`garuda.core.read_model.requested_model`, so a review that
    asked for one model and ran another is judged by the one that ran (#1149).
    Bounded; never raises.
    """
    if not isinstance(session_id, str) or not session_id:
        return []
    try:
        from garuda.core.read_model import requested_model

        meta = store.load_meta(session_id)
        found: list[str] = []
        summary = meta.get("usage_summary") if isinstance(meta, dict) else None
        rows = summary.get("segments") if isinstance(summary, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and isinstance(row.get("model"), str) and row["model"]:
                found.append(row["model"][:200])
        if not found and (confirmed := requested_model(meta)) is not None:
            found.append(confirmed)
    except Exception:
        return []
    return list(dict.fromkeys(found))[:MAX_REPORTED_MODELS]


def _text(value, name: str, limit: int, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ReviewInvalid(f"finding {name} must be non-empty text of at most {limit} characters")
    return value.strip()


def _finding(raw, index: int) -> dict:
    if not isinstance(raw, dict) or set(raw) - _STRUCTURED_FIELDS:
        raise ReviewInvalid(f"finding {index} must be an object with only "
                            f"{', '.join(sorted(_STRUCTURED_FIELDS))}")
    severity = raw.get("severity")
    if severity not in SEVERITIES:
        raise ReviewInvalid(f"finding {index} severity must be one of {', '.join(SEVERITIES)}")
    path = _text(raw.get("path"), "path", 300)
    normal = posixpath.normpath(path)
    if normal.startswith(("/", "../")) or normal == ".." or "\\" in path:
        raise ReviewInvalid(f"finding {index} path must be workspace-relative")
    lines = raw.get("lines")
    if lines is not None and not (
            isinstance(lines, list) and len(lines) == 2
            and all(type(n) is int and n >= 1 for n in lines) and lines[0] <= lines[1]):
        raise ReviewInvalid(f"finding {index} lines must be [start, end] with 1 <= start <= end")
    requirement = raw.get("requirement")
    if requirement is not None and not (isinstance(requirement, str)
                                        and re.fullmatch(_ID, requirement.strip(), re.I)):
        raise ReviewInvalid(f"finding {index} requirement must be an id like R1 or R3a")
    confidence = raw.get("confidence")
    if confidence is not None and confidence not in ("low", "medium", "high"):
        raise ReviewInvalid(f"finding {index} confidence must be low, medium or high")
    return {"severity": severity, "path": normal, "lines": lines,
            "message": _text(raw.get("message"), "message", MAX_FINDING_CHARS),
            "evidence": _text(raw.get("evidence"), "evidence", MAX_FINDING_CHARS),
            "verification": _text(raw.get("verification"), "verification", MAX_FINDING_CHARS),
            "confidence": confidence,
            **({"requirement": canonical_id(requirement)} if requirement is not None else {})}


def _parse_structured(text: str) -> Review:
    """A version 2 review: strict, bounded, and never approval when invalid."""
    if len(text.encode("utf-8")) > MAX_REVIEW_BYTES:
        raise ReviewInvalid(f"structured review exceeds {MAX_REVIEW_BYTES} bytes")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ReviewInvalid(f"structured review is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) - {"version", "verdict", "findings",
                                                  "requirements"}:
        raise ReviewInvalid("structured review must be an object with version, verdict, "
                            "findings and optional requirements")
    if data.get("version") != STRUCTURED_VERSION:
        raise ReviewInvalid(f"unknown structured review version {data.get('version')!r}")
    verdict = data.get("verdict")
    if verdict not in ("approve", "changes"):
        raise ReviewInvalid(f"unknown verdict {verdict!r}")
    raw = data.get("findings")
    if not isinstance(raw, list) or len(raw) > MAX_FINDINGS:
        raise ReviewInvalid(f"findings must be a list of at most {MAX_FINDINGS}")
    structured = [_finding(item, index) for index, item in enumerate(raw, start=1)]

    def summary(f: dict) -> str:
        where = f["path"] + (f":{f['lines'][0]}-{f['lines'][1]}" if f["lines"] else "")
        return (f"{where}: {f['message']} (evidence: {f['evidence']}; "
                f"verify: {f['verification']})")[:MAX_FINDING_CHARS * 3]

    requirements = _structured_requirements(data.get("requirements", []))
    if verdict == "changes" and not structured and not _unmet(requirements):
        raise ReviewInvalid("`verdict: changes` needs at least one finding or unmet requirement")
    return Review(verdict, [(f["severity"], (f"{f['requirement']}: " if f.get("requirement")
                                             else "") + summary(f)) for f in structured],
                  structured, requirements)


def _structured_requirements(raw) -> list[tuple[str, str, str]]:
    if not isinstance(raw, list) or len(raw) > MAX_REQUIREMENTS:
        raise ReviewInvalid(f"requirements must be a list of at most {MAX_REQUIREMENTS}")
    out = []
    for index, item in enumerate(raw, start=1):
        if (not isinstance(item, dict) or set(item) - {"id", "status", "evidence"}
                or not isinstance(item.get("id"), str)
                or not re.fullmatch(_ID, item["id"].strip(), re.I)
                or item.get("status") not in REQUIREMENT_STATUSES):
            raise ReviewInvalid(f"requirement {index} must be an object with an id like R1 or R3a, "
                                f"a status of {', '.join(REQUIREMENT_STATUSES)} and evidence")
        out.append((canonical_id(item["id"]), item["status"],
                    _text(item.get("evidence"), "evidence", MAX_FINDING_CHARS)))
    return out


PACKET_VERSION = 2
MAX_PACKET_FILES = 200


#: Python bytecode caches: ``*.pyc``/``*.pyo`` files directly inside a ``__pycache__/``
#: directory, where CPython writes them whenever code runs. Generated, never source: a
#: review packet counts them instead of listing them. Any other file stays listed, even
#: one inside ``__pycache__/`` and above all a ``*.pyc`` anywhere else: a sourceless
#: ``module.pyc`` beside the code is importable, so it is reviewed like source.
BYTECODE_SUFFIXES = (".pyc", ".pyo")


def bytecode_cache(path) -> bool:
    """Whether ``path`` is a bytecode cache file inside ``__pycache__/`` (:data:`BYTECODE_SUFFIXES`)."""
    parts = str(path).replace("\\", "/").split("/")
    return (len(parts) >= 2 and parts[-2] == "__pycache__"
            and parts[-1].lower().endswith(BYTECODE_SUFFIXES))


def source_paths(changed: list | None) -> list | None:
    """``changed`` without its bytecode caches (``None`` stays unknown)."""
    return None if changed is None else [p for p in changed if not bytecode_cache(p)]


def change_list_total(changed: list, recorded) -> int | None:
    """How many files really changed: the recorded total, else unknown at the cut."""
    from garuda.workspace.evidence import META_PATH_LIMIT

    if type(recorded) is int and recorded >= len(changed):
        return recorded
    # Session meta keeps at most META_PATH_LIMIT paths; a full list without a
    # recorded total may have been cut, so its size is not the total.
    return len(changed) if len(changed) < META_PATH_LIMIT else None


def change_list_complete(changed: list | None, recorded) -> bool | None:
    """Whether ``changed`` is the whole change set: ``None`` when that is unknown."""
    if changed is None:
        return None
    total = change_list_total(changed, recorded)
    return None if total is None else total == len(changed)


CHECKS_NOTE = (
    "Garuda runs these exact commands after the review settles, under its own control, "
    "against the reviewed candidate; their result gates the flow. You cannot run them. "
    "Do not block on missing test or lint evidence for them: mark a requirement they "
    "would show `unverified` (which does not block), not `unmet`, and raise no blocker "
    "or major finding only for that missing evidence. A review is not verification.")
MAX_PACKET_CHECKS = 32
MAX_CHECK_CHARS = 500


def checks_block(commands: list | None) -> dict:
    """The packet's ``checks`` block: the fixed one when there are no commands."""
    if not commands:
        return {"status": "not_in_packet",
                "note": "acceptance checks run separately after review settles; "
                        "a review is not verification"}
    return {"status": "after_review",
            "commands": [str(c)[:MAX_CHECK_CHARS] for c in commands[:MAX_PACKET_CHECKS]],
            "note": CHECKS_NOTE}


def check_commands(request) -> list[str] | None:
    """Redacted, single-line display strings of a frozen check request's commands
    (never their environment); ``None`` when there is no request or no checks."""
    import shlex

    from garuda.context.redact import redact_text

    checks = getattr(request, "checks", None)
    if not checks:
        return None
    out = []
    for check in checks:
        text = check.run if isinstance(check.run, str) else shlex.join(check.run)
        if check.cwd != ".":
            text += f" (in {check.cwd})"
        if check.mode == "docker":
            text += " [docker]"
        out.append(" ".join(redact_text(text)[0].split()))
    return out


def build_packet(*, task: str, step: dict, reviewer: dict, spec: dict, candidate: dict,
                 changed: list | None, reviewer_plan: dict | None, no_edits: bool,
                 changed_total: int | None = None, version_binds: bool = True,
                 config: dict | None = None, diff: dict | None = None,
                 attempts: dict | None = None, earlier_reviews: dict | None = None,
                 checks: list | None = None, patch_change: str | None = None) -> dict:
    """The bounded evidence a reviewer is given, with a digest of it.

    Built from the reviewed step's own receipt and session records; a manifest
    that was not recorded is ``unknown``, never an empty change set, and a list
    that may have been cut is never reported complete. ``changed_total`` is the
    recorded size of the full change list, when it was recorded. The binding
    to the candidate is enforced only when its workspace version is known and
    ``version_binds`` (the version can tell workspaces apart). ``config`` is the
    loader evidence for changed configuration files, ``unknown`` when absent.
    ``diff`` carries bounded patch excerpts from the session's diff owner.
    ``attempts`` names the reviewed step's first and latest attempts the
    change list and excerpts cover and ``baseline_session``, the first session
    of the first attempt, whose baseline both compare the candidate with
    (version 2, #814). ``earlier_reviews`` is the reviewer's own findings of
    earlier rounds (:func:`garuda.flows.memory.earlier_reviews`, #816); it is
    present from round 2 only, so a round-1 packet is unchanged, and the digest
    covers it.

    ``checks`` is the display strings of the flow's acceptance check commands
    (:func:`check_commands`, #1192). With some, the packet's ``checks`` block lists
    them and tells the reviewer they run after the review, under Garuda's control,
    and gate the result; the digest covers that text. Without, the block is the
    fixed ``not_in_packet`` one, so a flow without checks is unchanged.

    Python bytecode caches in ``changed`` (:func:`bytecode_cache`) are not listed:
    ``changed.bytecode_caches`` counts them, and ``total`` and ``complete`` still
    account for them. That block is present only when there are some, so a packet
    without bytecode caches is unchanged, and the digest covers it like the rest.
    """
    import hashlib

    listed = source_paths(changed)
    bytecode = 0 if changed is None else len(changed) - len(listed)
    files = None if listed is None else [str(p) for p in listed][:MAX_PACKET_FILES]
    total = None if changed is None else change_list_total(changed, changed_total)
    enforced = candidate.get("workspace_version") is not None and version_binds
    packet = {
        "version": PACKET_VERSION,
        "task": task[:4000],
        "criteria": {"reviewed_step": step["id"], "reviewed_role": reviewed_role(step),
                     "max_rounds": spec.get("max_rounds", 1),
                     "independent": spec.get("independent", True)},
        "candidate": candidate,
        "attempts": {**(attempts or {"first": None, "latest": None, "baseline_session": None}),
                     "note": "changed files and diff excerpts cover every attempt from the "
                             "first, compared with the baseline of the first attempt's first "
                             "session (baseline_session)"},
        "binding": {"enforced": enforced,
                    "note": "the workspace must still match this candidate version" if enforced
                    else "the candidate workspace version is unknown or cannot tell "
                         "workspaces apart; a change to the workspace cannot be detected"},
        "changed": {"files": files, "total": total,
                    "complete": None if total is None else total == len(files) + bytecode,
                    "status": "unknown" if changed is None else "recorded",
                    **({"bytecode_caches": {
                        "count": bytecode,
                        "note": "Python bytecode caches (*.pyc, *.pyo inside "
                                "__pycache__/) changed; they are generated when code runs, so "
                                "they are counted here and not listed or excerpted"}}
                       if bytecode else {})},
        "reviewer": {"step": reviewer["id"], "role": reviewer["role"], "no_edits": no_edits,
                     "plan": reviewer_plan},
        "config": config or {"status": "unknown", "files": []},
        "diff": diff if diff is not None else {
            "status": "unknown", "files": [], "complete": None,
            "files_omitted": total, "bytes_shown": 0,
            "bytes_total": None, "bytes_omitted": None},
        "checks": checks_block(checks),
    }
    if earlier_reviews is not None:
        packet["earlier_reviews"] = earlier_reviews
    if patch_change is not None:  # #1205: Garuda's measure; absent with the switch off
        packet["patch_change"] = patch_change
    packet["digest"] = "sha256:" + hashlib.sha256(
        json.dumps(packet, sort_keys=True, default=str).encode()).hexdigest()
    return packet


def packet_coverage(packet: dict) -> str:
    """How much of the change set a packet showed: ``partial`` when its changed-file list
    or its diff excerpts were cut at their bounds (``complete: false``), ``complete``
    when both are whole, else ``unknown``. Read from the packet; its digest is unchanged."""
    marks = [(packet.get(part) or {}).get("complete") for part in ("changed", "diff")]
    if False in marks:
        return "partial"
    return "complete" if all(mark is True for mark in marks) else "unknown"


def render_packet(packet: dict | None, marker: str | None = None) -> str:
    """The packet as fenced data for the reviewer's prompt (see :mod:`garuda.flows.prompting`)."""
    from garuda.flows.prompting import render_packet as render

    return render(packet, marker)
