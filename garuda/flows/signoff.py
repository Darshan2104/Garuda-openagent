"""Sign-off steps (#1053): a flow waits for a person to approve an artifact.

A ``signoff`` step (``garuda.yaml``, behind ``approvals.signoff_steps``) launches
no agent. It shows the artifact of the plain role step just before it (its
*producer*) and stops the flow with the resumable :data:`WAIT_STOP` until a
person answers with ``garuda flow signoff``. ``garuda flow resume`` then reads
the answer again: an approval lets the flow continue; a rejection with a note
runs the producer once more with the note fenced as untrusted text, up to
``max_rounds`` times, and otherwise stops the flow with :data:`REJECTED_STOP`.
A wait past ``timeout_min`` stops the flow with :data:`EXPIRED_STOP`; it never
approves.

Every record is bound to the digest of the artifact shown
(``<step>-<digest>.{request,decision,returned}.json``) and written once
(``O_EXCL``). The gate only ever reads the records of the artifact's current
digest, so a sign-off for an earlier version of the artifact is stale and is
asked for again. Records live in ``<flow dir>/signoffs/``, never in receipts or
the journal, so a checked flow's evidence and resume checkpoint are untouched;
the definition digest a checked flow binds covers the step's settings.

``by`` is an unauthenticated label (the OS user name unless given). A sign-off
is never a review: it records nothing a review approval reads.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import stat
from pathlib import Path

WAIT_STOP = "flow.signoff_wait"
REJECTED_STOP = "flow.signoff_rejected"
EXPIRED_STOP = "flow.signoff_expired"
#: A dashboard-started flow cannot pause for a sign-off yet.
UNSUPPORTED_STOP = "flow.signoff_unsupported"
DISABLED_STOP = "flow.signoff_disabled"
NOTE_MAX = 4000
BY_MAX = 64
DIRECTORY = "signoffs"
REQUEST, DECISION, RETURNED = "request", "decision", "returned"


class SignoffError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _now() -> _dt.datetime:
    """The only clock this module reads (tests replace it)."""
    return _dt.datetime.now(_dt.timezone.utc)


def _stamp(when: _dt.datetime) -> str:
    return when.isoformat(timespec="seconds")


def directory(store, flow_session: str) -> Path:
    from garuda.flows.engine import flow_dir

    return flow_dir(store, flow_session) / DIRECTORY


def _path(store, flow_session: str, step: str, digest: str, kind: str) -> Path:
    if not (isinstance(digest, str) and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest)):
        raise SignoffError("signoff.invalid", "an artifact digest is 64 lowercase hex characters")
    return directory(store, flow_session) / f"{step}-{digest}.{kind}.json"


def _read(path: Path) -> dict | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise SignoffError("signoff.invalid", f"{path.name} is not a regular file")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise SignoffError("signoff.invalid", f"{path.name} is not a record")
    return record


def _write_once(path: Path, record: dict) -> bool:
    """Write ``record`` unless the file exists; True when this call wrote it."""
    path.parent.mkdir(mode=0o700, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o400)
    except FileExistsError:
        return False
    try:
        os.write(fd, json.dumps(record, sort_keys=True, indent=1).encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def _bound(record: dict | None, step: str, digest: str) -> dict | None:
    """``record`` only when it names this step and this digest."""
    if record is None:
        return None
    if record.get("step") != step or record.get("digest") != digest:
        raise SignoffError("signoff.invalid", "a sign-off record names another step or artifact")
    return record


def request(store, flow_session: str, step: dict, ref) -> dict:
    """The request to sign off on ``ref`` at ``step``: written once, then kept as is."""
    path = _path(store, flow_session, step["id"], ref.digest, REQUEST)
    now = _now()
    timeout = step["signoff"].get("timeout_min")
    _write_once(path, {
        "step": step["id"], "digest": ref.digest, "artifact": ref.to_dict(),
        "requested_at": _stamp(now),
        "expires_at": _stamp(now + _dt.timedelta(minutes=timeout)) if timeout else None})
    return _bound(_read(path), step["id"], ref.digest)


def decision(store, flow_session: str, step: str, digest: str) -> dict | None:
    """The answer recorded for exactly this artifact digest, or None."""
    return _bound(_read(_path(store, flow_session, step, digest, DECISION)), step, digest)


def returned(store, flow_session: str, step: str, digest: str) -> dict | None:
    """The mark that this rejection's note was sent back, or None."""
    return _read(_path(store, flow_session, step, digest, RETURNED))


def mark_returned(store, flow_session: str, step: str, digest: str, attempt: int) -> None:
    """Record that this rejection's note goes to producer ``attempt`` (idempotent).

    The attempt bounds the rerun: once that attempt finished, the note was
    answered, and the same rejection never reruns the producer again.
    """
    _write_once(_path(store, flow_session, step, digest, RETURNED),
                {"step": step, "digest": digest, "attempt": attempt, "at": _stamp(_now())})


def _records(store, flow_session: str, kind: str) -> list[dict]:
    root = directory(store, flow_session)
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.glob(f"*.{kind}.json")):
        record = _read(path)
        if record is not None:
            out.append(record)
    return out


def rounds_used(store, flow_session: str, step: str) -> int:
    """How many rejection notes this step already sent back."""
    return sum(1 for r in _records(store, flow_session, RETURNED) if r.get("step") == step)


def expired(record: dict) -> bool:
    at = record.get("expires_at")
    return isinstance(at, str) and _now() >= _dt.datetime.fromisoformat(at)


def pending(store, flow_session: str, meta: dict) -> dict | None:
    """The open request of a flow parked at a sign-off step, read only, or None."""
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if meta.get("flow_state") != "stopped" or stop.get("code") != WAIT_STOP:
        return None
    open_ = [r for r in _records(store, flow_session, REQUEST)
             if r.get("step") == stop.get("step")
             and decision(store, flow_session, r["step"], r["digest"]) is None]
    return max(open_, key=lambda r: r.get("requested_at") or "", default=None)


def decisions(store, flow_session: str) -> list[dict]:
    """Every recorded answer, oldest first."""
    return sorted(_records(store, flow_session, DECISION), key=lambda r: r.get("at") or "")


def clean_note(note: str) -> str:
    """A rejection note as stored: bounded, without control characters, redacted."""
    from garuda.context.redact import redact_text

    text = note.strip() if isinstance(note, str) else ""
    if not text or len(text) > NOTE_MAX:
        raise SignoffError("signoff.note_invalid", f"a note is 1 to {NOTE_MAX} characters")
    if any(c not in "\n\t" and (ord(c) < 32 or 127 <= ord(c) < 160) for c in text):
        raise SignoffError("signoff.note_invalid",
                           "a note must not contain control characters other than newlines "
                           "and tabs")
    return redact_text(text)[0]


def _by(value: str | None) -> str:
    if value is None:
        import getpass

        try:
            value = getpass.getuser()
        except (KeyError, OSError):
            value = "unknown"
    text = " ".join(str(value).split())[:BY_MAX]
    return text or "unknown"


def answer(store, flow_session: str, meta: dict, *, approve: bool, note: str | None = None,
           digest: str | None = None, by: str | None = None) -> dict:
    """Record a person's answer to the pending sign-off; never writes ``meta.json``.

    Refused unless the flow is parked at a sign-off (``signoff.not_pending``),
    ``digest`` (when given) is the pending artifact's (``signoff.stale``), the
    wait has not run out (``signoff.expired``) and nobody answered yet
    (``signoff.already_decided``). A note goes only with a rejection.
    """
    if approve and note is not None:
        raise SignoffError("signoff.note_invalid", "a note goes with a rejection only")
    cleaned = clean_note(note) if note is not None else None
    record = pending(store, flow_session, meta)
    stop = meta.get("flow_stop") if isinstance(meta.get("flow_stop"), dict) else {}
    if record is None and stop.get("code") == WAIT_STOP and meta.get("flow_state") == "stopped":
        raise SignoffError("signoff.already_decided", "this artifact was already answered; "
                           f"`garuda flow resume {flow_session}` acts on the answer")
    if record is None:
        raise SignoffError("signoff.not_pending", f"flow {flow_session} is not waiting for a "
                           "sign-off")
    if digest is not None and digest != record["digest"]:
        raise SignoffError("signoff.stale", f"the artifact waiting for a sign-off is "
                           f"{record['digest']}, not {digest}; show it again and answer for it")
    if expired(record):
        raise SignoffError("signoff.expired", f"the sign-off wait ran out at "
                           f"{record['expires_at']}; the flow stops when resumed")
    out = {"step": record["step"], "digest": record["digest"],
           "decision": "approved" if approve else "rejected", "by": _by(by),
           "at": _stamp(_now()), **({"note": cleaned} if cleaned is not None else {})}
    if not _write_once(_path(store, flow_session, record["step"], record["digest"], DECISION),
                       out):
        raise SignoffError("signoff.already_decided", "this artifact was already answered")
    return out
