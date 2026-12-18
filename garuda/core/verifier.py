import asyncio
import inspect
import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from garuda.core import evidence
from garuda.core.session_fork import INHERITED_CONTEXT_KEY, inherited_sources
from garuda.types import AgentConfig, Message, Role
from garuda.workspace.health import EnvironmentUnavailableError
from garuda.workspace.protocol import Environment

if TYPE_CHECKING:
    from garuda.core.permissions import PermissionEngine
    from garuda.model.protocol import Model
from garuda.model import accounting

logger = logging.getLogger(__name__)

# Timeout (seconds) for each evidence-gathering git command.
EVIDENCE_COMMAND_TIMEOUT = 10.0

# Timeout (seconds) for each agent-supplied verification command. Bounded so a
# command that never returns (e.g. a test runner entering watch mode) can't hang
# the completion gate indefinitely.
VERIFICATION_COMMAND_TIMEOUT = 300.0

# How many trailing conversation messages are rendered for the LLM verdict.
EVIDENCE_MESSAGE_WINDOW = 15

# Per-message content truncation when rendering conversation evidence.
EVIDENCE_CONTENT_CHARS = 1200

# Ratio above which two numbers in the summary are flagged as possibly contradictory.
CONTRADICTION_RATIO = 10.0

_NUMBER_RE = re.compile(r"-?\d[\d,]*\.?\d*")


def _significant_numbers(text: str) -> list[float]:
    values: list[float] = []
    for token in _NUMBER_RE.findall(text or ""):
        try:
            value = abs(float(token.replace(",", "")))
        except ValueError:
            continue
        if value != 0:
            values.append(value)
    return values


def has_numeric_contradiction(text: str, ratio: float = CONTRADICTION_RATIO) -> bool:
    """True if two numbers in ``text`` differ by more than ``ratio``×.

    Used only as a soft hint to the LLM verifier (not a hard gate): it is
    deliberately permissive, so the judge — which understands context like
    '1000 files in 5 seconds' — makes the final call.
    """
    numbers = _significant_numbers(text)
    if len(numbers) < 2:
        return False
    return max(numbers) / min(numbers) > ratio


# A summary's claim to have written a named file (#1220). The parser will never
# be exact, so the gate rejects only a claimed file that is also missing with no
# write sign (`CompletionVerifier._unwritten_claim`); the parser is tightened so
# that a missing file that is only mentioned is not claimed either:
#
# - A write verb counts only in first-person or agentless past or perfect form:
#   "Wrote", "I wrote", "Created", "have saved". Every word between the clause
#   start and the verb must be in `_CLAIM_LEAD_WORDS`, so "Settings are saved",
#   "The script wrote", "could not write" and "x.md was not created" claim nothing.
# - A verb after a be-word (`_BE_WORDS`) earlier in the same sentence part is a
#   description, even across "and" ("Settings are loaded and saved to x.json"),
#   unless a first-person pronoun leads the verb ("x.md was empty and I wrote y.md").
# - The claimed file is the verb's direct object ("Wrote the summary file x.md"),
#   or the target after "to", "into" or "as". A file after a subject word ("of",
#   "for", "about", "on", "from", "with", "using", "summarising", ...), an "-ing"
#   word or any other preposition is what the write is about, not what was
#   written. A "to"/"into"/"as" not followed by a file (after optional
#   determiners) is an infinitive or a phrase ("to write results to out.csv",
#   "as requested") and ends the object. So does a relative or subordinate clause
#   ("that", "which", "if", ...): "Wrote a test that checks out.md" claims nothing.
# - "Updated" takes only its direct object ("Updated the output name to
#   out.csv" names a new value, not a written file), a negative object ("Wrote
#   nothing to x.md") claims nothing, and a leading Markdown list marker or
#   emphasis ("- Wrote x.md", "**Wrote** x.md") does not hide a claim.
# - A be-word carries across commas within one sentence ("Notes are read, then
#   saved to out.md" is a description); it resets only at ". ; : ! ?" or a newline.
#
# The token's extension must be a common file type (`_CLAIM_EXTENSIONS`), so
# "1.2", "config.timeout" and "os.path.join" are not files.
_FILE_TOKEN_RE = re.compile(
    r"^[`'\"]?(?P<path>[\w./\\-]*\w\.(?P<ext>[A-Za-z][A-Za-z0-9]{0,7}))[`'\"]?[,)]?$"
)
_SENTENCE_PART_RE = re.compile(r"[.;:!?](?=\s|$)|\n")
_PAST_WRITE_VERBS = frozenset("wrote created saved updated".split())
_HAVE_WORDS = frozenset("have i've we've".split())
_FIRST_PERSON = frozenset("i we i've we've".split())
_CLAIM_LEAD_WORDS = _FIRST_PERSON | _HAVE_WORDS | frozenset(
    "also then successfully just now finally already".split())
_BE_WORDS = frozenset("is are was were be been being gets will".split())
# Words that end the clause the verb's object is read from.
_CLAUSE_JOINERS = frozenset("and or but then because while so after before".split())
_TARGET_WORDS = frozenset("to into as".split())
# An object that says nothing was written: "Wrote nothing to x.md", "Saved no changes".
_NEGATIVE_OBJECTS = frozenset("nothing no none".split())
# A Markdown list marker or quote before the verb: "- Wrote x.md", "1) Created y.md".
_LIST_MARKER_RE = re.compile(r"^(?:[-*+>]|\d+[.)])$")
# Words that may sit between "to"/"into"/"as" and the target file.
_DETERMINERS = frozenset("the a an new file this its their our my your".split())
# A relative or subordinate clause after the object: its files are not written.
_OBJECT_STOP_WORDS = frozenset(
    "that which who whom whose where when whenever if whether so unless until "
    "since once".split())
# A file after one of these is what the written thing is about, its source or
# its location, not the file that was written: "a summary of notes.md", "tests
# for utils.py", "notes on plan.md", "the import in main.py".
_SUBJECT_WORDS = frozenset(
    "of for about on from with using via like than against regarding describing "
    "summarising summarizing covering per based in at under inside within near by "
    "over across through without onto upon".split())
_CLAIM_EXTENSIONS = frozenset("""
    md markdown txt rst adoc tex org log csv tsv json jsonl ndjson yaml yml toml ini cfg
    conf env xml html htm css scss sass less svg png jpg jpeg gif webp pdf ipynb py pyi
    js mjs cjs jsx ts tsx vue svelte go rs java kt kts scala c h cc cpp cxx hpp cs swift
    rb php pl lua r jl sh bash zsh ps1 bat sql proto graphql gradle lock patch diff dat
    out bin gz zip tar parquet
""".split())


def _plain(word: str) -> str:
    return word.lower().replace("\u2019", "'").strip("`'\",)*_")


def _claimed_object(words: list[str], verb: str = "") -> list[str]:
    """The files a write verb's object and to/into/as target name.

    For "updated" only the direct object counts: its to/into/as target is
    usually a new value ("Updated the output name to out.csv"), not a file that
    was written. A negative object ("Wrote nothing to x.md") claims nothing.
    """
    claims: list[str] = []
    state, taken = "object", False
    if words and _plain(words[0]) in _NEGATIVE_OBJECTS:
        return claims
    for word in words:
        plain = _plain(word)
        if plain in _CLAUSE_JOINERS or plain in _OBJECT_STOP_WORDS or "(" in word:
            break
        if verb == "updated" and plain in _TARGET_WORDS:
            break
        token = _FILE_TOKEN_RE.match(word)
        is_file = bool(token) and token.group("ext").lower() in _CLAIM_EXTENSIONS
        if plain in _TARGET_WORDS:
            state = "target"
        elif is_file:
            if state == "target" or (state == "object" and not taken):
                claims.append(token.group("path"))
                taken, state = True, "skip"
        elif state == "target" and plain not in _DETERMINERS:
            # "to write ...", "as requested": an infinitive or phrase, not a target.
            break
        elif plain in _SUBJECT_WORDS or plain.endswith("ing"):
            state = "skip"
        if word.endswith(","):
            break
    return claims


def claimed_written_files(summary: str) -> list[str]:
    """The files a ``task_complete`` summary says the agent wrote (#1220).

    A heuristic, tuned to miss rather than over-read: a mention ("read notes.md",
    "x-summary.md already existed", "a summary of notes.md"), a description
    ("Settings are saved to x.json") and a negated or future write are not
    claims. Over-reading is still safe: the gate rejects a claim only when the
    file is missing and the session shows no sign of writing it.
    """
    claims: list[str] = []
    for part in _SENTENCE_PART_RE.split(summary or ""):
        words = part.split()
        clause_start, seen_be = 0, False
        for index, word in enumerate(words):
            plain = _plain(word)
            if index == clause_start and _LIST_MARKER_RE.match(word):
                clause_start = index + 1
                continue
            if plain in _CLAUSE_JOINERS:
                clause_start = index + 1
                continue
            if index and words[index - 1].endswith(","):
                # A comma starts a new clause but not a new sentence: a be-word
                # before it still makes a later verb a description.
                clause_start = index
            previous = _plain(words[index - 1]) if index else ""
            is_verb = plain in _PAST_WRITE_VERBS or (
                plain == "written" and previous in _HAVE_WORDS)
            if not is_verb:
                seen_be = seen_be or plain in _BE_WORDS
                continue
            lead = [_plain(w) for w in words[clause_start:index]]
            first_person = any(w in _FIRST_PERSON for w in lead)
            if any(w not in _CLAIM_LEAD_WORDS for w in lead) or (seen_be and not first_person):
                continue
            for path in _claimed_object(words[index + 1:], plain):
                if path not in claims:
                    claims.append(path)
    return claims


_APPROVE_WORDS = ("approve", "pass", "yes", "true", "ok", "accept")
_REJECT_WORDS = ("reject", "fail", "no", "false", "deny")


def _extract_json_object(text: str) -> dict | None:
    """Best-effort pull a single JSON object out of a model reply.

    Tries the whole string, then a ```json fenced block, then the widest
    ``{...}`` span. Returns ``None`` if nothing parses to a dict.
    """
    candidates: list[str] = [text]
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        candidates.append(fence.group(1))
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            obj = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return obj
    return None


def parse_verdict(text: str) -> tuple[bool | None, str]:
    """Parse a verifier reply into ``(approved, reason)``.

    Prefers a structured JSON object ``{"verdict": "APPROVED"|"REJECTED",
    "reason": "..."}``; falls back to a leading ``APPROVED``/``REJECTED`` token so
    plain-text replies still work. Returns ``(None, "")`` when neither shape is
    present, so the caller can fail closed.
    """
    text = (text or "").strip()
    if not text:
        return None, ""

    obj = _extract_json_object(text)
    if obj is not None and "verdict" in obj:
        verdict = str(obj.get("verdict", "")).strip().lower()
        reason = str(obj.get("reason", "")).strip()
        if verdict.startswith(_APPROVE_WORDS):
            return True, reason
        if verdict.startswith(_REJECT_WORDS):
            return False, reason

    # Plain-text fallback: only the first non-empty (markdown-stripped) line counts.
    for line in text.splitlines():
        stripped = line.strip().strip("#*_`> ").strip()
        if not stripped:
            continue
        upper = stripped.upper()
        if upper.startswith("APPROVED"):
            return True, stripped
        if upper.startswith("REJECTED"):
            return False, stripped
        break
    return None, ""


async def gather_git_evidence(env: Environment) -> str:
    """Collect `git status --short` and `git diff HEAD --stat` from the workspace.

    Returns an empty string when the workspace is not a git repository or when
    git is unavailable. Individual command failures are tolerated silently.
    """
    try:
        probe = await env.execute(
            "git rev-parse --is-inside-work-tree", timeout=EVIDENCE_COMMAND_TIMEOUT
        )
    except Exception:
        return ""
    if probe.exit_code != 0:
        return ""

    # Both are read-only git queries with no dependence on each other, so they run
    # concurrently. The probe stays ahead of them because it decides whether they
    # are worth running at all. Output order is fixed by the command tuple, not by
    # which finished first.
    commands = ("git status --short", "git diff HEAD --stat")
    outcomes = await asyncio.gather(
        *(env.execute(command, timeout=EVIDENCE_COMMAND_TIMEOUT) for command in commands),
        return_exceptions=True,
    )
    sections: list[str] = []
    for command, result in zip(commands, outcomes, strict=True):
        if isinstance(result, BaseException) or result.exit_code != 0:
            continue
        output = result.stdout.strip() or "(no output)"
        sections.append(f"$ {command}\n{output}")
    return "\n\n".join(sections)


def render_messages_compact(
    messages: list[Message],
    limit: int = EVIDENCE_MESSAGE_WINDOW,
    max_chars: int = EVIDENCE_CONTENT_CHARS,
) -> str:
    """Render the last `limit` messages compactly: role, truncated content, tool call names."""
    lines: list[str] = []
    for message in messages[-limit:]:
        role = message.role.value if isinstance(message.role, Role) else str(message.role)
        content = " ".join((message.content or "").split())
        if len(content) > max_chars:
            content = content[:max_chars] + "..."
        line = f"[{role}] {content}"
        if message.tool_calls:
            names = ", ".join(call.name for call in message.tool_calls)
            line += f" (tool calls: {names})"
        lines.append(line)
    return "\n".join(lines)


def _render_completion_conversation(messages: list[Message]) -> tuple[str, str]:
    """Exclude fork history before selecting the recent completion evidence."""
    current = []
    sources = inherited_sources(messages)
    summaries = 0
    for message in messages:
        if INHERITED_CONTEXT_KEY not in message.metadata:
            current.append(message)
            continue
        inherited = message.metadata[INHERITED_CONTEXT_KEY]
        if isinstance(inherited, dict) and inherited.get("derived_from") == "compaction_summary":
            summaries += 1
    excluded = len(messages) - len(current)
    notice = ""
    if excluded:
        derived = f", including {summaries} compaction summaries of inherited history" if summaries else ""
        notice = (
            f"{excluded} messages were inherited by context fork from session {', '.join(sorted(sources))}"
            f"{derived}; they are historical and are not evidence for the current workspace."
        )
    return render_messages_compact(current), notice


@dataclass
class VerificationResult:
    approved: bool
    checklist: dict[str, bool] = field(default_factory=dict)
    feedback: str | None = None
    commands_unexamined: bool = field(default=False, kw_only=True)
    # Observed output of each verification command, so the judge reasons about
    # what the workspace actually printed rather than the agent's account of it.
    evidence: list[dict] = field(default_factory=list)
    #: The session's workspace delta from its recorded baseline, when the entry
    #: point supplied one. Kept apart from ``evidence`` (command outputs only).
    workspace: dict = field(default_factory=dict)
    # Policy refusals never judge the commands, including ones not yet run.
    permission_denied: bool = False
    has_command_evidence: bool = False
    authoritative_grader_verdict: bool | None = None


@dataclass
class CompletionGateState:
    """Verdict history for one run, so a rejection constrains the next attempt.

    Without this each ``task_complete`` is judged in isolation, and the cheapest
    way past a rejection is to resubmit with the failing check removed.
    """

    rejections: int = 0
    approvals: int = 0
    rejected_command_sets: list[frozenset[str]] = field(default_factory=list)
    last_feedback: str | None = None
    # Consecutive contract rejections naming the exact same outstanding criteria.
    # A gate that keeps returning an identical demand the agent cannot satisfy is
    # not steering it, and the run has no way out but the turn cap.
    contract_reject_streak: int = 0
    last_outstanding: frozenset[str] | None = None
    # Set once the gate has given up on the contract. Latched, so the run reports
    # the stall a single time instead of on every later attempt.
    contract_yielded: bool = False
    # Set once the gate has refused a completion whose latest check predates an edit
    # (#988). Latched: the refusal asks once, then a resubmission is judged as before.
    stale_check_refused: bool = False

    def record_rejection(self, commands: list[str], feedback: str | None) -> None:
        """Record a rejection that actually judged the evidence.

        Only for verdicts that examined ``commands`` and found them wanting —
        those are the ones a resubmission must improve on. A rejection made on
        other grounds must use :meth:`record_unexamined_rejection`.
        """
        self.rejections += 1
        self.rejected_command_sets.append(frozenset(commands))
        self.last_feedback = feedback

    def record_contract_rejection(self, feedback: str | None) -> None:
        """Record a rejection made on acceptance-criteria grounds only.

        Deliberately does **not** add the attempt's commands to
        ``rejected_command_sets``: the contract gate refuses before any evidence
        is run, so it has formed no opinion about those commands. Filing them as
        rejected evidence caused a lockout — the agent was told to resolve its
        criteria, did so, resubmitted the same (perfectly good) commands, and
        ``weaker_than_rejected`` then called that a resubmission. The only escape
        was to invent a verification command it never needed, so runs burned to
        the turn cap with the work already correct on disk.
        """
        self.record_unexamined_rejection(feedback)

    def record_unexamined_rejection(self, feedback: str | None) -> None:
        """Count a refusal without judging the attempt's command set."""
        self.rejections += 1
        self.last_feedback = feedback

    def note_contract_rejection(self, criterion_ids: list[str]) -> int:
        """Count consecutive rejections demanding the identical criteria.

        Returns the streak length. Any change in the outstanding set means the
        agent is making progress, so the count restarts.
        """
        current = frozenset(criterion_ids)
        if self.last_outstanding is not None and current == self.last_outstanding:
            self.contract_reject_streak += 1
        else:
            self.contract_reject_streak = 1
            self.last_outstanding = current
        return self.contract_reject_streak

    def weaker_than_rejected(self, commands: list[str]) -> bool:
        """True if this attempt offers nothing the rejected attempts did not.

        Equal or narrower evidence after a rejection means the agent resubmitted
        instead of responding to the feedback.
        """
        if not self.rejections:
            return False
        candidate = frozenset(commands)
        return any(candidate <= previous for previous in self.rejected_command_sets)


RESUBMIT_FEEDBACK = (
    "Completion rejected: this is attempt {attempt} and it presents no new evidence.\n"
    "The previous attempt was rejected for this reason:\n{prior}\n\n"
    "Resubmitting the same (or fewer) verification commands cannot change the outcome. "
    "Before calling task_complete again, actually fix the gap and supply at least one "
    "verification command that was not in the rejected attempt."
)

WEAK_EVIDENCE_FEEDBACK = (
    "Completion rejected: none of your verification commands can fail if the work is wrong.\n"
    "{breakdown}\n"
    "A command counts as evidence only when a wrong result would make it exit non-zero. "
    "Run the deliverable and assert on what it produces — for example execute the program "
    "and check its output (`... | grep -q EXPECTED`), diff against expected content "
    "(`diff -u expected.txt actual.txt`), or run the project's own test command. "
    "Then call task_complete again with that command included."
)

NO_EVIDENCE_FEEDBACK = (
    "Completion rejected: task_complete was called with no verification_commands.\n"
    "State how the result was checked by supplying at least one command that executes the "
    "deliverable and exits non-zero if the result is wrong."
)

UNRESOLVED_FAILURE_FEEDBACK = (
    "Completion rejected: the last check this run executed failed, and the verification "
    "offered now only inspects content.\n"
    "Last executed check (exit non-zero): `{command}`\n"
    "{breakdown}\n"
    "Showing that a file exists or what it contains does not undo a failed build, compile "
    "or test. Fix the cause, run a command that exercises the result (build, compile, run "
    "the program or its tests) until it passes, and include that command in "
    "verification_commands. If the task only asks you to report or explain the failure, "
    "not to make it pass, call task_complete without verification_commands and say so in "
    "the summary; it is then recorded as no_evidence, not as a passed self-check."
)

STALE_CHECK_FEEDBACK = (
    "Completion rejected: files were edited after the last check this run executed, and "
    "the verification offered now runs no check, so nothing has tested the final state.\n"
    "Last executed check (before the edit): `{command}`\n"
    "Run it, or a check that covers the edit, again now and include it in "
    "verification_commands. If the edit cannot affect any check, say why in the summary "
    "and call task_complete again."
)


def has_discriminating_evidence(observed: list[dict]) -> bool:
    """True when at least one examined command could have failed if the work were wrong.

    The line between ``self_check: passed`` and ``no_evidence``. An exit-0 `cat` or
    `ls` proves a file is there, not that the work is right, so inspection- and
    syntax-class results are recorded but do not make a self-check pass.
    """
    return any(
        entry.get("class") in (evidence.EXECUTION, evidence.ASSERTION) for entry in observed
    )


def _verification_segments(
    commands: list[str], enabled: bool
) -> list[tuple[bool, list[tuple[int, str]]]]:
    """Split verification commands into contiguous ``(is_parallel, [(i, cmd)])`` segments.

    Indices are carried through because ``checklist`` keys are ``verify_cmd_<i>`` in the
    agent's original numbering, and a segment walk must not renumber them.

    A lone side-effect-free command is emitted as a serial segment: there is nothing to
    overlap it with, and the serial path is the one whose screening cannot raise a
    prompt that would not otherwise have happened.
    """
    if not enabled:
        return [(False, [(index, command)]) for index, command in enumerate(commands)]
    segments: list[tuple[bool, list[tuple[int, str]]]] = []
    for index, command in enumerate(commands):
        free = evidence.is_side_effect_free(command)
        if segments and segments[-1][0] == free:
            segments[-1][1].append((index, command))
            continue
        segments.append((free, [(index, command)]))
    return [(free and len(group) > 1, group) for free, group in segments]


def group_command(group: list[tuple[int, str]], index: int) -> str:
    """The command at ``index`` within a segment."""
    return next(command for i, command in group if i == index)


UNWRITTEN_CLAIM_FEEDBACK = (
    "Completion rejected: your summary says you wrote {files}, but {it_does} not exist "
    "in the workspace and nothing in this session wrote {it} — no successful write_file "
    "or edit on {that_path}, and no shell command naming {it}. Write the {file} (for example "
    "with write_file), then call task_complete again. If you did not write {it}, correct "
    "the summary instead."
)


def _unwritten_claim_feedback(names: str, count: int) -> str:
    one = count == 1
    return UNWRITTEN_CLAIM_FEEDBACK.format(
        files=names, it_does="it does" if one else "they do", it="it" if one else "them",
        that_path="that path" if one else "those paths", file="file" if one else "files")


def _rel_path(path: str, root: str) -> str:
    """``path`` relative to the workspace root, without a leading ``./``."""
    path = str(path).replace("\\", "/").strip()
    if root and path.startswith(root + "/"):
        path = path[len(root) + 1:]
    while path.startswith("./"):
        path = path[2:]
    return path


def _same_file(claim: str, written: str) -> bool:
    """Equal, or one is the other with leading directories: summaries name basenames."""
    return claim == written or written.endswith("/" + claim) or claim.endswith("/" + written)


async def _may_exist(env: Environment, path: str) -> bool:
    """False only when the environment says the file is not there."""
    try:
        await env.read_bytes(path, max_bytes=0)
    except FileNotFoundError:
        return False
    except Exception:
        return True  # unreadable, too large, or no such capability: not evidence of absence
    return True


class CompletionVerifier:
    @staticmethod
    def _has_authoritative_grader(config: AgentConfig) -> bool:
        """True when ``config.answer_check`` claims to be the oracle for this task.

        A hook sets ``authoritative = False`` to say it can only ever *reject* —
        that its silence means "no opinion", not "approved". Only an authoritative
        grader may stand in for the evidence screen.
        """
        hook = getattr(config, "answer_check", None)
        if not callable(hook):
            return False
        return bool(getattr(hook, "authoritative", True))

    async def verify_with_commands(
        self,
        task: str,
        summary: str,
        verification_commands: list[str],
        env: Environment,
        config: AgentConfig,
        permissions: "PermissionEngine | None" = None,
        model: "Model | None" = None,
        messages: list[Message] | None = None,
        answer_rationale: str | None = None,
        gate: CompletionGateState | None = None,
        workspace_delta_loader=None,
        latest_execution: dict | None = None,
        session_writes: dict | None = None,
    ) -> VerificationResult:
        # A run whose entry point recorded a session baseline may complete only
        # when the verifier can read that exact record.  This is deliberately
        # here, at the decision point, rather than as runner-only metadata:
        # otherwise a broken record could still receive an approved
        # task_complete verdict.  The delta is attached as evidence
        # (`VerificationResult.workspace`) and is one of the signs the
        # unwritten-file rule accepts (`_unwritten_claim`).
        if workspace_delta_loader is None:
            return await self._verify(
                task, summary, verification_commands, env, config, permissions,
                model, messages, answer_rationale, gate, latest_execution,
                session_writes=session_writes,
            )
        try:
            # Git and hashing are blocking; keep them off the event loop.
            delta = await asyncio.to_thread(workspace_delta_loader)
        except Exception as exc:
            return VerificationResult(
                approved=False,
                checklist={"workspace_baseline": False},
                feedback=(
                    "Completion rejected: the authoritative workspace baseline "
                    f"is unavailable ({type(exc).__name__})."
                ),
                workspace={"attribution": "unavailable", "error": type(exc).__name__},
                commands_unexamined=True,
            )
        # An unattributable delta (non-repo, non-local) carries only its
        # `attribution` reason — never an empty "nothing changed" list.
        workspace = delta.to_evidence()
        result = await self._verify(
            task, summary, verification_commands, env, config, permissions,
            model, messages, answer_rationale, gate, latest_execution,
            session_writes=session_writes, changed=workspace.get("changed"),
        )
        result.checklist = {**result.checklist, "workspace_baseline": True}
        result.workspace = workspace
        return result

    async def _unwritten_claim(
        self,
        summary: str,
        env: Environment,
        session_writes: dict | None,
        changed: list | None,
        checklist: dict,
    ) -> "VerificationResult | None":
        """Refuse a summary claiming a file that is missing and was never written (#1220).

        Runs before verification commands and any judge, so the rejection is
        unexamined. The parser (`claimed_written_files`) will never be exact, so a
        claim is refused only when both hold: the file does not exist in the
        workspace now (relative paths resolve against the workspace root), and
        the session shows no write sign for it — a successful write-tool call on
        that path, the session delta listing it, or a ``bash`` command whose text
        contains its file name. A file that exists is never refused, whatever the
        summary says; the accepted cost is that a false claim to have *updated*
        an existing file is not caught. The delta alone is not a sign of absence:
        it omits git-ignored files. When the caller gives no record the rule is
        skipped, and an existence check that cannot be read counts as existing,
        so ambiguity never rejects.
        """
        if session_writes is None:
            return None
        claims = claimed_written_files(summary)
        if not claims:
            return None
        root = (getattr(env, "workspace_root", "") or "").rstrip("/")
        written = [_rel_path(p, root) for p in session_writes.get("paths", ())] + \
            [_rel_path(str(p), root) for p in changed or ()]
        commands = list(session_writes.get("bash", ()))
        missing = []
        for claim in claims:
            path = _rel_path(claim, root)
            name = path.rsplit("/", 1)[-1]
            if any(_same_file(path, w) for w in written):
                continue
            # The basename as a whole name, so "test_utils.py" does not stand
            # for utils.py; a path prefix ("out/x.md", "/app/x.md") is fine.
            named = re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w-])")
            if any(named.search(command) for command in commands):
                continue
            if await _may_exist(env, claim):
                continue
            missing.append(claim)
        checklist["claimed_files_written"] = not missing
        if not missing:
            return None
        names = ", ".join(f"`{name}`" for name in missing)
        return VerificationResult(
            approved=False,
            checklist=checklist,
            feedback=_unwritten_claim_feedback(names, len(missing)),
            commands_unexamined=True,
        )

    async def _verify(
        self,
        task: str,
        summary: str,
        verification_commands: list[str],
        env: Environment,
        config: AgentConfig,
        permissions: "PermissionEngine | None",
        model: "Model | None",
        messages: list[Message] | None,
        answer_rationale: str | None,
        gate: CompletionGateState | None,
        latest_execution: dict | None = None,
        *,
        session_writes: dict | None = None,
        changed: list | None = None,
    ) -> VerificationResult:
        if not config.enable_verifier:
            return VerificationResult(approved=True, checklist={"disabled": True})

        checklist = {
            "summary_present": bool(summary.strip()),
            "summary_length": len(summary.strip()) >= 10,
        }
        if not checklist["summary_present"]:
            return VerificationResult(
                approved=False,
                checklist=checklist,
                feedback="Completion rejected: provide a non-empty summary in task_complete.",
                commands_unexamined=True,
            )
        if not checklist["summary_length"]:
            return VerificationResult(
                approved=False,
                checklist=checklist,
                feedback="Completion rejected: summary is too short. Explain what was done and how it was verified.",
                commands_unexamined=True,
            )
        unwritten = await self._unwritten_claim(summary, env, session_writes, changed, checklist)
        if unwritten is not None:
            return unwritten

        # A resubmission that drops the check it just failed is the cheapest way
        # past the gate, so it is refused before anything is executed.
        if gate is not None and gate.weaker_than_rejected(verification_commands):
            checklist["new_evidence"] = False
            return VerificationResult(
                approved=False,
                checklist=checklist,
                feedback=RESUBMIT_FEEDBACK.format(
                    attempt=gate.rejections + 1,
                    prior=(gate.last_feedback or "(no feedback recorded)")[:800],
                ),
            )

        # Evidence screen. Commands that cannot fail are not evidence, so a
        # completion resting entirely on them is rejected before it is trusted.
        # Skipped when an *authoritative* domain grader is configured: that grader
        # *is* the oracle, and demanding the agent supply its own on top would
        # reject work an external check has already judged.
        #
        # Authority is the hook's own claim, not an inference from its presence. An
        # advisory check — one that can only reject, e.g. eval's DeliverableCheck —
        # is a necessary condition, never a sufficient one, so treating it as the
        # oracle would quietly retire the evidence screen in exchange for a check
        # that a file exists. Absent the attribute the hook is taken as
        # authoritative, which is the older behaviour and the safe reading of a
        # grader wired in deliberately.
        if config.require_discriminating_evidence and not self._has_authoritative_grader(config):
            if not verification_commands:
                checklist["evidence_present"] = False
                return VerificationResult(
                    approved=False, checklist=checklist, feedback=NO_EVIDENCE_FEEDBACK
                )
            screen = evidence.summarize(verification_commands)
            checklist["evidence_discriminating"] = bool(screen["n_discriminating"])
            if not screen["n_discriminating"]:
                breakdown = "\n".join(
                    f"  - `{command}` — {evidence.weakness_reason(command)}"
                    for command in verification_commands
                )
                return VerificationResult(
                    approved=False,
                    checklist=checklist,
                    feedback=WEAK_EVIDENCE_FEEDBACK.format(breakdown=breakdown),
                )

        observed: list[dict] = []
        early = await self._run_commands(
            verification_commands, env, config, permissions, checklist, observed
        )
        if early is not None:
            return early

        # Stability: the same checks run twice in a row must agree. A result
        # that holds once and not twice is not a result — it depends on state
        # the first run consumed or created.
        if config.require_stable_verification:
            unstable = await self._recheck_stability(observed, env, permissions, checklist)
            checklist["verification_stable"] = unstable is None
            if unstable is not None:
                return unstable

        unresolved = self._unresolved_failure(observed, config, latest_execution, checklist)
        if unresolved is not None:
            return unresolved
        stale = self._stale_check(observed, config, latest_execution, checklist, gate)
        if stale is not None:
            return stale

        # Optional domain grader (research/coding/eval profiles plug in their own
        # correctness check without core knowing the benchmark). A returned
        # VerificationResult is authoritative; None means "no opinion".
        answer_check = getattr(config, "answer_check", None)
        if callable(answer_check):
            try:
                verdict = answer_check(env)
                if inspect.isawaitable(verdict):
                    verdict = await verdict
            except Exception:
                logger.exception("answer_check hook raised; rejecting to fail closed")
                checklist["answer_check_error"] = True
                return VerificationResult(
                    approved=False,
                    checklist=checklist,
                    feedback="Completion rejected: answer_check hook failed.",
                    commands_unexamined=True,
                )
            if verdict is not None:
                authoritative = self._has_authoritative_grader(config)
                # An advisory hook's approval is not honoured: it declared that it
                # can only reject, so an `approved=True` from it is a bug in the
                # hook, and letting it through would skip the judge on the strength
                # of a check that never claimed to be sufficient. Downgraded to
                # "no opinion" rather than raising — the run should not die because
                # a plugged-in checker overstated itself.
                if verdict.approved and not authoritative:
                    logger.warning(
                        "answer_check declared authoritative=False but returned an approval; "
                        "treating it as no opinion and continuing to the verdict."
                    )
                else:
                    return replace(
                        verdict,
                        evidence=verdict.evidence or observed,
                        authoritative_grader_verdict=verdict.approved if authoritative else None,
                        has_command_evidence=has_discriminating_evidence(observed),
                    )

        if model is not None:
            verdict = await self._llm_verdict(
                task=task,
                summary=summary,
                env=env,
                model=model,
                messages=messages,
                checklist=checklist,
                answer_rationale=answer_rationale,
                observed=observed,
            )
            verdict.evidence = observed
            verdict.has_command_evidence = has_discriminating_evidence(observed)
            return verdict

        # No judge model wired. The deterministic gate above has already required
        # discriminating evidence and seen it pass, so approving here rests on
        # observed exit codes rather than on the agent's own account.
        return VerificationResult(
            approved=True, checklist=checklist, evidence=observed,
            has_command_evidence=has_discriminating_evidence(observed),
        )

    def _unresolved_failure(
        self,
        observed: list[dict],
        config: AgentConfig,
        latest_execution: dict | None,
        checklist: dict,
    ) -> "VerificationResult | None":
        """Refuse inspection-only verification offered over a failed execution.

        The pattern: a compile, build or test fails, and the agent then "verifies"
        with `cat file` — which exits 0 because the file exists — and finishes. The
        evidence screen catches this when ``require_discriminating_evidence`` is on;
        this rule covers the postures that leave it off (interactive), where an
        inspection-only completion is otherwise approved.

        Deliberately narrow. It fires only when *all* of these hold:

        - the agent offered verification commands, and none is execution- or
          assertion-class (a command-free completion stays the documented
          ``no_evidence`` approval, so report-only tasks can still finish);
        - the most recent execution- or assertion-class shell command the run
          executed exited non-zero, so the newest real signal about the work is a
          failure that nothing since has contradicted;
        - the run is not read-only, and no authoritative grader is the oracle.
        """
        if latest_execution is None or not latest_execution.get("failed"):
            return None
        if not observed or has_discriminating_evidence(observed):
            return None
        if getattr(config, "permission_mode", None) == "readonly":
            return None
        if self._has_authoritative_grader(config):
            return None
        checklist["latest_execution_passed"] = False
        breakdown = "\n".join(
            f"  - `{entry['command']}` — {evidence.weakness_reason(entry['command'])}"
            for entry in observed
        )
        return VerificationResult(
            approved=False,
            checklist=checklist,
            evidence=observed,
            feedback=UNRESOLVED_FAILURE_FEEDBACK.format(
                command=str(latest_execution.get("command", ""))[:300], breakdown=breakdown,
            ),
            # Recorded without locking the command set out: the remedy may be the
            # command-free completion this feedback offers for report-only tasks.
            commands_unexamined=True,
        )

    def _stale_check(
        self,
        observed: list[dict],
        config: AgentConfig,
        latest_execution: dict | None,
        checklist: dict,
        gate: CompletionGateState | None,
    ) -> "VerificationResult | None":
        """Refuse, once, a completion whose last check ran before the last edit (#988).

        The verification commands offered at the gate run now, after every edit, so
        a discriminating one among them already tests the final state. This covers
        the rest: the run executed a check, then edited files with an edit tool, and
        now offers no execution- or assertion-class command (or none at all). The
        latest check then describes a workspace that no longer exists. Not for a
        read-only run or under an authoritative grader. Refused once per run, so an
        agent with a reason the edit cannot matter is never locked out.
        """
        if latest_execution is None or latest_execution.get("failed"):
            return None
        if not latest_execution.get("edited_after") or has_discriminating_evidence(observed):
            return None
        if getattr(config, "permission_mode", None) == "readonly":
            return None
        if self._has_authoritative_grader(config):
            return None
        if gate is None or gate.stale_check_refused:
            return None
        gate.stale_check_refused = True
        checklist["checked_after_last_edit"] = False
        return VerificationResult(
            approved=False,
            checklist=checklist,
            evidence=observed,
            feedback=STALE_CHECK_FEEDBACK.format(
                command=str(latest_execution.get("command", ""))[:300]),
            commands_unexamined=True,
        )

    # -- running the agent's verification commands -----------------------------

    async def _run_commands(
        self,
        commands: list[str],
        env: Environment,
        config: AgentConfig,
        permissions: "PermissionEngine | None",
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        """Run the agent's verification commands, appending to ``observed`` in order.

        Returns a rejection result if one should end verification here, else None.

        Commands run one at a time except where a contiguous run of them is
        *side-effect free* (``evidence.is_side_effect_free``), in which case that run
        is gathered. Contiguity matters for the same reason it does in the agent loop:
        `make build` followed by `./run` are not independent, and only adjacent
        non-mutating readers can be reordered relative to each other at all.
        """
        for parallel, group in _verification_segments(
            commands, enabled=bool(getattr(config, "parallel_verification", True))
        ):
            if parallel:
                early = await self._run_group_concurrently(
                    group, env, permissions, checklist, observed
                )
            else:
                early = await self._run_group_serially(
                    group, env, permissions, checklist, observed
                )
            if early is not None:
                return early
        return None

    async def _run_group_serially(
        self,
        group: list[tuple[int, str]],
        env: Environment,
        permissions: "PermissionEngine | None",
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        """Screen-then-execute, one command at a time.

        Byte-for-byte the pre-existing behaviour, and the path every command that
        might write still takes. Screening stays interleaved with execution here on
        purpose: a permission decision can prompt the user, so screening a command
        that a preceding failure means we will never run would raise a prompt that
        never used to appear.
        """
        for index, command in group:
            denied = await self._screen(command, index, permissions, checklist, observed)
            if denied is not None:
                return denied
            failed = await self._execute_one(command, index, env, checklist, observed)
            if failed is not None:
                return failed
        return None

    async def _run_group_concurrently(
        self,
        group: list[tuple[int, str]],
        env: Environment,
        permissions: "PermissionEngine | None",
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        """Gather a run of side-effect-free commands, reporting outcomes in order.

        Two behaviour deltas against the serial path, both inherent to running things
        at once rather than in sequence, and both bounded by the fact that every
        command here is a non-mutating reader:

        - every command in the group is screened and executed even if an earlier one
          fails, where the serial path would have stopped;
        - a failing group therefore reports evidence for commands the serial path
          would not have run.

        Neither can change the verdict: the rejection reported is still the
        first-in-order failure, with the same feedback text.
        """
        # Screen in order, stopping at the first denial so nothing past it is
        # screened — matching the serial path's prompt behaviour on a denial.
        runnable: list[tuple[int, str]] = []
        denial: tuple[int, str] | None = None
        for index, command in group:
            allowed, reason = await self._permit(command, permissions)
            if not allowed:
                denial = (index, reason or "")
                break
            runnable.append((index, command))

        if runnable:
            outcomes = await asyncio.gather(
                *(
                    env.execute(command, timeout=VERIFICATION_COMMAND_TIMEOUT)
                    for _, command in runnable
                ),
                return_exceptions=True,
            )
            # A dead workspace aborts the run; it must never be folded into a
            # completion verdict, so it is surfaced before any result is recorded.
            for outcome in outcomes:
                if isinstance(outcome, EnvironmentUnavailableError):
                    raise outcome
            first_failure: "VerificationResult | None" = None
            for (index, command), outcome in zip(runnable, outcomes, strict=True):
                failed = self._record_outcome(command, index, outcome, checklist, observed)
                # Keep walking so `observed` holds the whole group, but report the
                # first failure in the agent's own command order.
                if failed is not None and first_failure is None:
                    first_failure = failed
            if first_failure is not None:
                return first_failure

        if denial is not None:
            index, reason = denial
            return self._denied(group_command(group, index), index, reason, checklist, observed)
        return None

    async def _permit(
        self, command: str, permissions: "PermissionEngine | None"
    ) -> tuple[bool, str | None]:
        if permissions is None:
            return True, None
        return await permissions.evaluate_tool_call("bash", {"command": command})

    async def _screen(
        self,
        command: str,
        index: int,
        permissions: "PermissionEngine | None",
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        allowed, reason = await self._permit(command, permissions)
        if allowed:
            return None
        return self._denied(command, index, reason, checklist, observed)

    def _denied(
        self,
        command: str,
        index: int,
        reason: str | None,
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult":
        checklist[f"verify_cmd_{index}"] = False
        return VerificationResult(
            approved=False,
            checklist=checklist,
            evidence=observed,
            permission_denied=True,
            feedback=(
                f"Verification command denied by permission policy: {command}"
                + (f" ({reason})" if reason else "")
            ),
        )

    async def _execute_one(
        self,
        command: str,
        index: int,
        env: Environment,
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        try:
            result = await env.execute(command, timeout=VERIFICATION_COMMAND_TIMEOUT)
        except EnvironmentUnavailableError:
            # The workspace is gone; the loop aborts the run. Never convert
            # this into a completion verdict of any kind.
            raise
        except Exception as exc:
            result = exc
        return self._record_outcome(command, index, result, checklist, observed)

    def _record_outcome(
        self,
        command: str,
        index: int,
        result,
        checklist: dict,
        observed: list[dict],
    ) -> "VerificationResult | None":
        """Fold one command's outcome into the checklist and evidence.

        Returns a rejection result if this command is grounds for one. Shared by both
        paths so a gathered command produces the same checklist key, the same evidence
        shape and the same feedback text as a serial one.
        """
        if isinstance(result, BaseException):
            checklist[f"verify_cmd_{index}"] = False
            return VerificationResult(
                approved=False,
                checklist=checklist,
                evidence=observed,
                feedback=(
                    f"Verification command could not be run "
                    f"({type(result).__name__}: {result}): "
                    f"{command}. Provide a command that completes within "
                    f"{int(VERIFICATION_COMMAND_TIMEOUT)}s."
                ),
            )
        checklist[f"verify_cmd_{index}"] = result.exit_code == 0
        observed.append(
            {
                "command": command,
                "class": evidence.classify_command(command),
                "exit_code": result.exit_code,
                "stdout": (result.stdout or "")[:EVIDENCE_CONTENT_CHARS],
                "stderr": (result.stderr or "")[:EVIDENCE_CONTENT_CHARS],
            }
        )
        if result.exit_code != 0:
            return VerificationResult(
                approved=False,
                checklist=checklist,
                evidence=observed,
                feedback=(
                    f"Verification command failed (exit {result.exit_code}): {command}\n"
                    f"stdout: {result.stdout}\nstderr: {result.stderr}"
                ),
            )
        return None

    async def _recheck_stability(
        self, observed: list[dict], env: Environment, permissions: "PermissionEngine | None",
        checklist: dict[str, bool],
    ) -> VerificationResult | None:
        """Re-authorize and repeat discriminating checks, rejecting the first failure.

        Only discriminating commands are repeated — re-running `cat` proves
        nothing and costs time — and only their exit codes are compared, since
        stdout legitimately varies (timings, ordering, temp paths).
        """
        for index, entry in enumerate(observed):
            if entry.get("class") not in (evidence.EXECUTION, evidence.ASSERTION):
                continue
            command = entry["command"]
            denied = await self._screen(command, index, permissions, checklist, observed)
            if denied is not None:
                return denied
            try:
                repeat = await env.execute(command, timeout=VERIFICATION_COMMAND_TIMEOUT)
            except EnvironmentUnavailableError:
                raise
            except Exception as exc:
                unavailable_reason = type(exc).__name__
            else:
                # Workspace backends report killed or interrupted commands with
                # a truncated timeout result. A completed exit 124 can still
                # be a genuine check failure.
                if repeat.exit_code == 124 and repeat.truncated:
                    unavailable_reason = "timed out"
                elif repeat.exit_code == entry["exit_code"]:
                    continue
                else:
                    return VerificationResult(
                        approved=False, checklist=checklist, evidence=observed,
                        feedback=(
                            f"Completion rejected: verification is not repeatable. `{command}` exited "
                            f"{entry['exit_code']} on the first run and {repeat.exit_code} on the repeat. "
                            "Make the work idempotent so both runs produce the same outcome."
                        ),
                    )
            checklist["verification_repeat_unavailable"] = True
            return VerificationResult(
                approved=False, checklist=checklist, evidence=observed,
                feedback=f"Completion rejected: stability re-check could not run "
                         f"({unavailable_reason}): {command}.",
            )
        return None

    async def _llm_verdict(
        self,
        task: str,
        summary: str,
        env: Environment,
        model: "Model",
        messages: list[Message] | None,
        checklist: dict[str, bool],
        answer_rationale: str | None = None,
        observed: list[dict] | None = None,
    ) -> VerificationResult:
        """One LLM call producing a structured APPROVED/REJECTED verdict.

        Fails **closed**: on model errors (after one retry) or an unparseable
        reply, the completion is rejected with feedback, because this is the
        completion gate — a broken verifier must not rubber-stamp wrong answers.
        """
        git_evidence = await gather_git_evidence(env)
        conversation, inherited_notice = _render_completion_conversation(messages or [])

        prompt_parts = [
            f"## Task\n{task}",
            f"## Agent's completion summary\n{summary}",
        ]
        if answer_rationale:
            prompt_parts.append(f"## Agent's rationale for the chosen answer\n{answer_rationale}")
        if observed:
            # The strongest evidence available: what the workspace printed when
            # the agent's own checks were executed. Judged ahead of the summary,
            # which is the agent's account of the same events.
            rendered = []
            for entry in observed:
                rendered.append(
                    f"$ {entry['command']}\n"
                    f"[class: {entry['class']}, exit: {entry['exit_code']}]\n"
                    f"stdout: {(entry['stdout'] or '(empty)').strip()}\n"
                    f"stderr: {(entry['stderr'] or '(empty)').strip()}"
                )
            prompt_parts.append(
                "## Verification commands actually executed (observed output)\n"
                + "\n\n".join(rendered)
            )
        if git_evidence:
            prompt_parts.append(f"## Git evidence from the workspace\n{git_evidence}")
        if conversation:
            prompt_parts.append(f"## Recent conversation (most recent last)\n{conversation}")
        if inherited_notice:
            prompt_parts.append(f"## Inherited context (excluded)\n{inherited_notice}")
        if has_numeric_contradiction(summary):
            note = (
                "## Caution\nThe summary contains numbers that differ by more than 10x. "
                "If these are competing candidate answers, the completion is ambiguous"
            )
            if answer_rationale:
                note += " — accept only if the rationale above clearly justifies the chosen one."
            else:
                note += (
                    " and no answer_rationale was provided — REJECT and ask the agent to "
                    "disambiguate. If the numbers are unrelated (e.g. counts vs durations), ignore this."
                )
            prompt_parts.append(note)
        prompt_parts.append(
            "## Checklist\n"
            "Evaluate the completion against this checklist:\n"
            "1. Does the observed command output actually demonstrate the task requirements "
            "are met — every requested file, name, format and value from the task statement?\n"
            "2. Was the work verified by evidence that could have failed, rather than by "
            "commands that exit 0 regardless (listing a file, printing content, compiling)?\n"
            "3. Are units, scale, and magnitude plausible and internally consistent?\n"
            "4. Any signs of premature completion (unfinished steps, unverified claims, "
            "requirements in the task that no command checked)?\n\n"
            "Weigh the observed output above the agent's summary: the summary is a claim, "
            "the output is what happened. If a requirement stated in the task has no "
            "corresponding evidence, REJECT and name the requirement.\n\n"
            'Reply with a single JSON object and nothing else:\n'
            '{"verdict": "APPROVED" or "REJECTED", "reason": "<one concise sentence>"}'
        )

        verifier_messages = [
            Message(
                role=Role.SYSTEM,
                content=(
                    "You are a strict task-completion verifier (for coding, research, and ops "
                    "tasks alike). Judge only on the evidence provided. Reply with a JSON object "
                    '{"verdict": "APPROVED" or "REJECTED", "reason": "..."} and nothing else.'
                ),
            ),
            Message(role=Role.USER, content="\n\n".join(prompt_parts)),
        ]

        response = None
        for attempt in range(2):  # one retry, then fail closed
            try:
                response = await accounting.tagged(model, "verifier").complete(verifier_messages)
                break
            except Exception:
                logger.warning("LLM verifier call failed (attempt %d/2)", attempt + 1, exc_info=True)
        if response is None:
            checklist["llm_verdict_error"] = True
            return VerificationResult(
                approved=False,
                checklist=checklist,
                feedback="Completion rejected: the verifier could not be reached to confirm the work.",
                commands_unexamined=True,
            )

        # Prefer a structured JSON verdict; fall back to an APPROVED/REJECTED prefix.
        text = (response.content or "").strip()
        approved, reason = parse_verdict(text)
        if approved is True:
            checklist["llm_verdict"] = True
            return VerificationResult(approved=True, checklist=checklist)
        if approved is False:
            checklist["llm_verdict"] = False
            return VerificationResult(
                approved=False,
                checklist=checklist,
                feedback=f"Completion rejected by verifier: {reason or text}",
            )

        logger.warning(
            "LLM verifier reply was not a parseable verdict; rejecting to fail closed. Reply: %.200s",
            text,
        )
        checklist["llm_verdict_unparseable"] = True
        return VerificationResult(
            approved=False,
            checklist=checklist,
            feedback=(
                "Completion rejected: verifier verdict was unclear. Re-state the outcome and how "
                "it was verified, then call task_complete again."
            ),
            commands_unexamined=True,
        )
