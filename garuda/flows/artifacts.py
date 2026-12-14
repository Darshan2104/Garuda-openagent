"""Typed step artifacts (plan task C.6a, #158).

A step produces an artifact only through the structured-output envelope at
the end of its final output::

    <garuda-artifact type="plan">
    ...
    </garuda-artifact>

Free text never satisfies an artifact, and any attribute other than ``type``
— a ``path`` above all — is ignored: Garuda decides where an artifact lives.

The envelope is read by a scanner, never cut at the first closing tag (#811).
The rules, exactly:

* Only two tags count: an opening tag ``<garuda-artifact>`` or
  ``<garuda-artifact ...attributes...>`` (on one or more lines, no ``<`` or
  ``>`` inside), and a closing tag ``</garuda-artifact>``. Everything else is
  text.
* Tags are counted in order. An opening tag outside any block starts a
  top-level block; inside a block, every opening tag adds one level and every
  closing tag removes one. The block ends at the closing tag that brings the
  depth back to zero, so a balanced envelope quoted inside a block (an example,
  a plan about Garuda itself) stays part of its content, tags included.
* A block's content is the text between its opening and its final closing
  tag, less one newline right after the opening tag and one right before the
  closing tag.
* Only top-level blocks are artifacts: the type comes from the top-level
  opening tag's ``type="..."``; a block without one or with an unknown type is
  skipped (its tags still count), extra attributes are ignored, and the last
  block of a type wins. So an agent that echoes the instruction example and
  then writes its real block at the end passes on the real block.
* Anything else is malformed and stops the step with
  ``flow.artifact_malformed``, never a shortened artifact: a closing tag
  outside any block (a stray one after the last block above all), and a block
  still open at the end of the output (unclosed, or a nested opening tag
  without its closing tag). :func:`store` also refuses content that does not
  encode as UTF-8 (a lone surrogate, as from an emoji split across two
  JSON-escaped stream chunks) with ``flow.artifact_malformed`` (#1032).

Artifact content is redacted with :func:`garuda.context.redact.redact_text`
(the consult path's redactor) before it is stored, so the file, its digest and
size, and what the next agent reads are the redacted text; the reference
records how many spans were removed as ``redactions`` (#812). A reference
written before that has no ``redactions`` and loads as ``None`` (unknown).
A ``review`` whose content parses as JSON (a structured review) is redacted
value by value and re-serialized, so a secret next to an escaped quote cannot
leave invalid JSON behind; when a secret spans the structure itself, or the
content is not JSON, the whole text is redacted as before.

Each artifact is bounded, stored once (exclusive, owner-only, no symlinks)
under the flow's own directory, and described by a reference: type, digest,
producer step and session, attempt, size, the workspace version it was
produced against, and its flow-relative path.

Before a step runs, every input it declares must resolve to an earlier
step's artifact whose file is still a regular, non-symlink file inside the
flow directory with the recorded digest and size; a workspace-bound one
(``patch``, ``review``, ``findings``) must also have been produced against the
workspace as it is now. A forged, escaping, symlinked or stale input refuses.

A ``patch`` is the producing step's short summary of its change (what changed
and why, the files touched, what the next step should know), never a diff:
Garuda attaches the diff it computes itself (#820). Parsing is unchanged, so
any text in the block is accepted. One exception to the staleness rule: a
later step that may edit, or that plans, may still read an earlier ``patch``
after the workspace moved on (``moved_on_ok``); the engine then says so in the
prompt. A read-only step, a reviewer, and every reader of a ``review`` or
``findings`` still refuse a stale input. References are unchanged, so
:data:`ARTIFACT_VERSION` is too.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from dataclasses import asdict, dataclass
from pathlib import Path

from garuda.config.garuda_yaml import ARTIFACTS
from garuda.context.redact import redact_text

MAX_ARTIFACT_CHARS = 64_000
ARTIFACT_VERSION = 1
#: Artifacts that describe the workspace as it was: stale once it changes. A
#: plan or notes describe the task and stay usable across a retry (C.7).
WORKSPACE_BOUND = ("patch", "review", "findings")
#: Workspace-bound types a later writing or planning step may still read after
#: the workspace moved on, with a note saying so (#820). A ``review`` or
#: ``findings`` judges one candidate and is never read past it.
MOVED_ON_READABLE = ("patch",)
#: What a ``patch`` block holds (#820): Garuda computes the diff itself.
PATCH_SUMMARY = ("The patch block is a short summary of your change, not a diff: what "
                 "changed and why, the files you touched, and anything the next step should "
                 "know. Do not paste a diff; Garuda attaches the real diff it computes from "
                 "the workspace.")
#: What a ``plan`` block holds (#988): the task's requirements as a numbered
#: ledger, facts kept apart from estimates, justified scope cuts, open questions.
PLAN_RULES = ("Start the plan with `requirements:`, one line per requirement the task (and "
              "any file it names) states, numbered R1, R2, ... (a sub-requirement may take one lowercase letter, R3a) in the task's own words. Mark "
              "what you checked as verified and every other value, cause or expected result "
              "as an estimate for later steps to re-derive. A scope cut (\"do not change X\") "
              "quotes the task text that allows it. End with `uncertainties:`: open questions, "
              "judgement calls and conflicting evidence that later steps must resolve.")
#: What a ``patch`` block also reports (#988): every requirement's status from a
#: check run after the last edit, and what became of the plan's uncertainties.
PATCH_REPORT = ("Also list each requirement (the plan's R1, R2, ... or your own from the task) "
                "as met, unmet or unverified with the check that shows it, run after your last "
                "edit, and say how you resolved each uncertainty and where you departed from "
                "the plan. When answering review findings, fix each one's cause wherever it "
                "occurs, then re-run every check, not only the one named.")
#: What a parallel group member's ``findings`` block starts with (#1174): the
#: same requirements ledger a ``review`` carries, which Garuda combines across
#: the group (:mod:`garuda.flows.requirements`).
FINDINGS_LEDGER = ("Start the findings block with `requirements:` and one line per requirement "
                   "the task states, as `- R1 met|unmet|unverified: the requirement; your "
                   "evidence` (a sub-requirement may take one lowercase letter, R3a), then your findings. Take the requirements from the task text "
                   "yourself and check each against the workspace; one you could not check is "
                   "unverified, not met. Garuda combines every reviewer's ledger into one table.")
#: A parallel group member that reads a plan (#1174): its ledger uses the plan's
#: ids, so every member's R1 is the same requirement and the table can join them.
PLAN_IDS_LEDGER = ("Number your requirements ledger with the plan's requirement ids exactly "
                   "(its R1, R2, ...), one line for each of them, so every reviewer's R1 is the "
                   "same requirement. Still check each against the task text and the workspace "
                   "yourself. A requirement the task states that the plan does not number gets "
                   "an id after the plan's last one; Garuda lists it apart.")
#: An opening (group 1: its attributes) or closing envelope tag.
_TAG = re.compile(r"<garuda-artifact(\s[^<>]*)?>|</garuda-artifact\s*>")
_TYPE = re.compile(r'\btype\s*=\s*"([a-z]+)"')


class ArtifactError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ArtifactRef:
    type: str
    digest: str
    producer_step: str
    producer_session: str
    attempt: int
    size: int
    workspace_version: str | None
    path: str  # relative to the flow directory
    version: int | None = ARTIFACT_VERSION
    #: Secret spans redacted before storing (#812); ``None`` on older references.
    redactions: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ArtifactRef":
        fields = {k: data[k] for k in cls.__dataclass_fields__
                  if k not in ("version", "redactions")}
        return cls(**fields, version=data.get("version"), redactions=data.get("redactions"))


def extract(output: str, *, types: tuple[str, ...] = ARTIFACTS) -> dict[str, str]:
    """``{type: content}`` from the top-level envelope blocks in ``output``, by
    the rules in the module docstring; ``flow.artifact_malformed`` when the
    envelope cannot be read unambiguously. ``types`` other than the artifact
    types read a block that is never an artifact (a long step's ``progress``)."""
    text = output or ""
    found: dict[str, str] = {}
    depth, start, attrs, opened = 0, 0, "", 0

    def malformed(at: int, what: str) -> ArtifactError:
        line = text.count("\n", 0, at) + 1
        return ArtifactError("flow.artifact_malformed",
                             f"{what} at line {line}; the artifact envelope is ambiguous, "
                             "so nothing was passed on")

    for tag in _TAG.finditer(text):
        if not tag.group().startswith("</"):
            if depth == 0:
                start, attrs, opened = tag.end(), tag.group(1) or "", tag.start()
            depth += 1
            continue
        if depth == 0:
            raise malformed(tag.start(), "a </garuda-artifact> outside any block")
        depth -= 1
        if depth:
            continue
        body = text[start:tag.start()]
        body = body.removeprefix("\n").removesuffix("\n")
        match = _TYPE.search(attrs)
        if match and match.group(1) in types:
            found[match.group(1)] = body
    if depth:
        raise malformed(opened, "a <garuda-artifact> block, or an opening tag nested in it, "
                        "that is never closed")
    return found


def instructions(outputs: list[str], *, ledger: bool = False, plan: bool = False) -> str:
    """The output instructions for ``outputs``; ``ledger``: a parallel group
    member's, whose ``findings`` start with a requirements ledger (#1174), numbered
    with the plan's ids when it reads a ``plan``."""
    if not outputs:
        return ""
    lines = ["End your answer with one block per output, exactly like this:"]
    # Every placeholder starts with "...your <type>": fake runtimes and existing
    # tooling key on it to find the blocks a prompt asks for.
    what = {"patch": ": a short summary of your change, not a diff"}
    lines += [f'<garuda-artifact type="{t}">\n...your {t}{what.get(t, "")}...\n</garuda-artifact>'
              for t in outputs]
    lines.append("Only these blocks are passed on; any text outside them is not.")
    if "plan" in outputs:
        lines.append(PLAN_RULES)
    if "patch" in outputs:
        lines += [PATCH_SUMMARY, PATCH_REPORT]
    if "review" in outputs:
        from garuda.flows.review import FORMAT

        # One format is offered (#821); parse() still accepts the structured one.
        lines.append(FORMAT)
    elif ledger and "findings" in outputs:
        lines.append(FINDINGS_LEDGER)
    if ledger and plan and ("review" in outputs or "findings" in outputs):
        lines.append(PLAN_IDS_LEDGER)
    return "\n".join(lines)


def _redact_json(content: str) -> tuple[str, list]:
    """Redact a JSON document string by string, or the whole text when it is not JSON."""
    try:
        data = json.loads(content)
    except ValueError:
        return redact_text(content)
    findings: list = []

    def walk(value):
        if isinstance(value, str):
            text, found = redact_text(value)
            findings.extend(found)
            return text
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {walk(key): walk(item) for key, item in value.items()}
        return value

    redacted = walk(data)
    if not findings:
        text = content
    else:
        text = json.dumps(redacted, ensure_ascii=False)
    # A secret that only shows across keys and values (``"password": "..."``)
    # is caught by the whole-text pass; that redaction wins over valid JSON.
    if redact_text(text)[1]:
        return redact_text(content)
    return text, findings


def store(flow_dir: Path, *, type: str, content: str, step: str, session_id: str,
          attempt: int, workspace_version: str | None) -> ArtifactRef:
    if type not in ARTIFACTS:
        raise ArtifactError("flow.artifact_type", f"{type!r} is not an artifact type")
    content, findings = _redact_json(content) if type == "review" else redact_text(content)
    redactions = sum(finding.count for finding in findings)
    if len(content) > MAX_ARTIFACT_CHARS:
        raise ArtifactError("flow.artifact_too_large",
                            f"{type} from {step} is {len(content)} characters "
                            f"(at most {MAX_ARTIFACT_CHARS})")
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError:
        raise ArtifactError("flow.artifact_malformed",
                            f"the {type} block from {step} has text that is not valid "
                            "Unicode (a lone surrogate); nothing was passed on") from None
    directory = flow_dir / "artifacts"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    rel = f"artifacts/{step}-{attempt}-{type}.txt"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(flow_dir / rel, flags, 0o400)
    complete = False
    try:
        written = 0
        while written < len(data):
            count = os.write(fd, data[written:])
            if count <= 0:
                raise OSError("flow artifact write made no progress")
            written += count
        os.fsync(fd)
        if os.fstat(fd).st_size != len(data):
            raise OSError("incomplete flow artifact write")
        complete = True
    finally:
        os.close(fd)
        if not complete:
            try:
                os.unlink(flow_dir / rel)
            except OSError:
                pass
    return ArtifactRef(type=type, digest=hashlib.sha256(data).hexdigest(), producer_step=step,
                       producer_session=session_id, attempt=attempt, size=len(data),
                       workspace_version=workspace_version, path=rel, redactions=redactions)


def load(flow_dir: Path, ref: ArtifactRef, *, workspace_version: str | None,
         moved_on_ok: bool = False) -> str:
    """The artifact's content, after every check in the module docstring.

    ``moved_on_ok`` lets a ``patch`` through after the workspace moved on
    (:func:`validate_content`).
    """
    if type(ref.version) is not int or ref.version != ARTIFACT_VERSION:
        raise ArtifactError("flow.input_version",
                            f"{ref.type} from {ref.producer_step} is artifact version "
                            f"{ref.version!r}; this Garuda reads version {ARTIFACT_VERSION}")
    root = flow_dir.resolve()
    path = (flow_dir / ref.path)
    if Path(ref.path).is_absolute() or ".." in Path(ref.path).parts:
        raise ArtifactError("flow.input_escapes", f"{ref.path} leaves the flow directory")
    try:
        info = os.lstat(path)
    except FileNotFoundError as exc:
        raise ArtifactError("flow.input_missing", f"{ref.path} is gone") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ArtifactError("flow.input_not_regular", f"{ref.path} is not a regular file")
    if root not in path.resolve().parents:
        raise ArtifactError("flow.input_escapes", f"{ref.path} leaves the flow directory")
    # Keep every parent anchored while opening the leaf. A path checked above
    # can be replaced with a symlink, FIFO or directory before the actual read.
    directory = None
    try:
        directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
        for part in Path(ref.path).parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0),
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(Path(ref.path).name, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
                     dir_fd=directory)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ArtifactError("flow.input_not_regular", f"{ref.path} is not a regular file")
            data = os.read(fd, MAX_ARTIFACT_CHARS * 4 + 1)
        finally:
            os.close(fd)
    except FileNotFoundError as exc:
        raise ArtifactError("flow.input_missing", f"{ref.path} is gone") from exc
    except OSError as exc:
        raise ArtifactError("flow.input_not_regular", f"{ref.path} cannot be opened without following links") from exc
    finally:
        if directory is not None:
            os.close(directory)
    return validate_content(ref, data, workspace_version=workspace_version,
                            moved_on_ok=moved_on_ok)


def moved_on(ref: ArtifactRef, workspace_version: str | None) -> bool:
    """Whether a workspace-bound artifact was produced against another workspace version."""
    return ref.type in WORKSPACE_BOUND and ref.workspace_version != workspace_version


def validate_content(ref: ArtifactRef, data: bytes, *, workspace_version: str | None,
                     moved_on_ok: bool = False) -> str:
    """The owner's byte/identity checks for granted reads and execution inputs.

    ``moved_on_ok`` is for a later writing or planning step only (#820): a
    :data:`MOVED_ON_READABLE` artifact from before the workspace moved on is
    then returned, and the caller must say so. Every other check still holds.
    """
    if type(ref.version) is not int or ref.version != ARTIFACT_VERSION:
        raise ArtifactError("flow.input_version", "unsupported artifact version")
    if len(data) != ref.size or hashlib.sha256(data).hexdigest() != ref.digest:
        raise ArtifactError("flow.input_forged",
                            f"{ref.path} does not match the digest its step recorded")
    if moved_on(ref, workspace_version) and not (moved_on_ok and ref.type in MOVED_ON_READABLE):
        raise ArtifactError(
            "flow.input_stale",
            f"{ref.type} from {ref.producer_step} was produced against another version "
            "of the workspace",
        )
    return data.decode("utf-8")
