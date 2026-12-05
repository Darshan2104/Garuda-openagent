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
changes`` still needs at least one real finding, and a "none" line never sits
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
    "or `verdict: changes`, then `findings:`, then one finding per line as "
    f"`- [{'|'.join(SEVERITIES)}] what is wrong and where`. "
    "To approve with no findings, write `verdict: approve` and `findings:` with "
    "nothing after it (no `- none` line). "
    "`verdict: changes` needs at least one finding; a blocker or major finding "
    "requests changes.")
_FINDING = re.compile(r"^-\s*\[(blocker|major|minor|nit)\]\s*(.+)$")
#: A line that says "no findings" (#761): ``none``, ``- none.``, ``No findings``,
#: ``n/a``, optionally followed by punctuation and a remark. ``None of ...`` is
#: not one.
_NO_FINDINGS = re.compile(
    r"^(?:-\s*)?(?:none|no findings?|no issues?(?: found)?|nothing(?: to report)?|n/a)"
    r"(?:\s*[.:;,!)\u2013\u2014-].*)?$", re.IGNORECASE)
STRUCTURED_VERSION = 2
MAX_REVIEW_BYTES = 64 * 1024
_STRUCTURED_FIELDS = {"severity", "path", "lines", "message", "evidence", "verification",
                      "confidence"}
#: The structured alternative :func:`parse` accepts. It is no longer offered in
#: prompts (#821): reviewers are told :data:`FORMAT` only.
STRUCTURED_FORMAT = (
    "Or return one JSON object instead: {\"version\": 2, \"verdict\": \"approve\"|\"changes\", "
    "\"findings\": [{\"severity\": \"blocker|major|minor|nit\", \"path\": \"relative/file\", "
    "\"lines\": [start, end] or null, \"message\": \"...\", \"evidence\": \"what shows it\", "
    "\"verification\": \"how to check a fix\", \"confidence\": \"low|medium|high\" (optional)}]}.")


class ReviewInvalid(Exception):
    pass


@dataclass
class Review:
    verdict: str  # approve | changes
    findings: list[tuple[str, str]] = field(default_factory=list)
    # Version 2 only: the validated finding objects behind ``findings``.
    structured: list[dict] | None = None

    @property
    def approved(self) -> bool:
        return self.verdict == "approve" and not any(
            s in ("blocker", "major") for s, _ in self.findings)

    def findings_text(self) -> str:
        return "\n".join(f"- [{s}] {t}" for s, t in self.findings)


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
    rest = lines[1:]
    if rest and rest[0].lower().startswith("findings:"):
        inline = rest[0].split(":", 1)[1].strip()
        if inline:
            if inline != "[]" and not _NO_FINDINGS.match(inline):
                raise ReviewInvalid(f"not a findings header: {rest[0][:80]!r}")
            marked_none = True
        rest = rest[1:]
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
    if verdict == "changes" and not findings:
        raise ReviewInvalid("`verdict: changes` needs at least one finding")
    if marked_none and findings:
        raise ReviewInvalid("a \"no findings\" line cannot stand beside findings")
    return Review(verdict, findings)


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
    confidence = raw.get("confidence")
    if confidence is not None and confidence not in ("low", "medium", "high"):
        raise ReviewInvalid(f"finding {index} confidence must be low, medium or high")
    return {"severity": severity, "path": normal, "lines": lines,
            "message": _text(raw.get("message"), "message", MAX_FINDING_CHARS),
            "evidence": _text(raw.get("evidence"), "evidence", MAX_FINDING_CHARS),
            "verification": _text(raw.get("verification"), "verification", MAX_FINDING_CHARS),
            "confidence": confidence}


def _parse_structured(text: str) -> Review:
    """A version 2 review: strict, bounded, and never approval when invalid."""
    if len(text.encode("utf-8")) > MAX_REVIEW_BYTES:
        raise ReviewInvalid(f"structured review exceeds {MAX_REVIEW_BYTES} bytes")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ReviewInvalid(f"structured review is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or set(data) - {"version", "verdict", "findings"}:
        raise ReviewInvalid("structured review must be an object with version, verdict, findings")
    if data.get("version") != STRUCTURED_VERSION:
        raise ReviewInvalid(f"unknown structured review version {data.get('version')!r}")
    verdict = data.get("verdict")
    if verdict not in ("approve", "changes"):
        raise ReviewInvalid(f"unknown verdict {verdict!r}")
    raw = data.get("findings")
    if not isinstance(raw, list) or len(raw) > MAX_FINDINGS:
        raise ReviewInvalid(f"findings must be a list of at most {MAX_FINDINGS}")
    structured = [_finding(item, index) for index, item in enumerate(raw, start=1)]
    if verdict == "changes" and not structured:
        raise ReviewInvalid("`verdict: changes` needs at least one finding")

    def summary(f: dict) -> str:
        where = f["path"] + (f":{f['lines'][0]}-{f['lines'][1]}" if f["lines"] else "")
        return (f"{where}: {f['message']} (evidence: {f['evidence']}; "
                f"verify: {f['verification']})")[:MAX_FINDING_CHARS * 3]

    return Review(verdict, [(f["severity"], summary(f)) for f in structured], structured)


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


def build_packet(*, task: str, step: dict, reviewer: dict, spec: dict, candidate: dict,
                 changed: list | None, reviewer_plan: dict | None, no_edits: bool,
                 changed_total: int | None = None, version_binds: bool = True,
                 config: dict | None = None, diff: dict | None = None,
                 attempts: dict | None = None, earlier_reviews: dict | None = None) -> dict:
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
        "criteria": {"reviewed_step": step["id"], "reviewed_role": step["role"],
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
        "checks": {"status": "not_in_packet",
                   "note": "acceptance checks run separately after review settles; "
                           "a review is not verification"},
    }
    if earlier_reviews is not None:
        packet["earlier_reviews"] = earlier_reviews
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
