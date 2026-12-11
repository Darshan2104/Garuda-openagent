"""Persistent session store: conversation state on disk, resumable across runs.

Layout (default root ``~/.agent/sessions``, ``~/.garuda/sessions`` back-compat;
override with ``GARUDA_SESSIONS_DIR``):

    <root>/<session_id>/
        meta.json        # task, model, agent, workspace, status, timestamps
        messages.json    # full Message list (including tool_calls) for resume
        events.jsonl     # incremental event log (crash-safe, appended live)
"""

import json
import logging
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from garuda.core.git_layout import git_checkout_root
from garuda.runtime.session import (
    HANDOFF_STATES,
    SESSION_SCHEMA_VERSION,
    RuntimeSegment,
    UnifiedSession,
    migrate_legacy_meta,
)
from garuda.runtime.session import (
    load_unified as _load_unified_session,
)
from garuda.types import AgentResult, Message, Role, ToolCall

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# A session ref must be a single path component: no separators, no traversal, no
# absolute paths. Refs reach this module from untrusted callers (the `resume`
# JSON-RPC param is client-controlled), and every on-disk path is derived by
# joining the ref onto the store root — so an unvalidated `../../x` would read
# arbitrary `messages.json` files straight into the model context.
_SESSION_REF_RE = re.compile(r"\A[A-Za-z0-9._-]+\Z")


def validate_session_ref(session_ref: str) -> str:
    """Return ``session_ref`` if it is a safe single path component, else raise.

    Rejects separators, ``..``/``.``, null bytes, and anything outside
    ``[A-Za-z0-9._-]`` so a ref can never escape the sessions root.
    """
    if not isinstance(session_ref, str) or not session_ref:
        raise ValueError("Session id must be a non-empty string.")
    if session_ref in (".", "..") or not _SESSION_REF_RE.match(session_ref):
        raise ValueError(
            f"Invalid session id {session_ref!r}: expected a bare id "
            "(letters, digits, '.', '-', '_' only — no path separators)."
        )
    return session_ref


def default_sessions_root() -> Path:
    override = os.environ.get("GARUDA_SESSIONS_DIR")
    if override:
        return Path(override).expanduser()
    from garuda.config.agent_home import global_home_dir

    return global_home_dir() / "sessions"


def _atomic_write_text(path: Path, text: str) -> None:
    """Write via a temp file + os.replace so a crash mid-write can't corrupt the target.

    The temp name carries the pid: a shared ``.tmp`` name means two concurrent
    writers scribble over each other's staging file and one publishes the other's
    half-written bytes, which is exactly the corruption os.replace is here to
    prevent.
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


@contextmanager
def _meta_lock(meta_path: Path) -> Iterator[None]:
    """Serialize read-modify-write cycles on ``meta_path`` across processes.

    The lock lives on a sidecar ``meta.json.lock`` rather than on meta.json
    itself, because publishing goes through ``os.replace`` — locking the target
    would leave each writer holding a lock on an inode the next replace detaches,
    which serializes nothing.

    Best-effort by design: on a platform without ``fcntl``, or a filesystem where
    locking fails, the cycle proceeds unlocked. A lost meta update degrades the
    session index; refusing to record the run at all would be worse.
    """
    if fcntl is None:
        yield
        return
    lock_path = meta_path.with_name(meta_path.name + ".lock")
    handle = None
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except OSError:
        if handle is not None:
            handle.close()
            handle = None
    try:
        yield
    finally:
        if handle is not None:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def merge_meta(meta_path: Path, updates: dict, *, initializing: bool = False) -> None:
    """Merge ``updates`` into the meta document under an exclusive lock.

    The single chokepoint for every meta read-modify-write. Two writers used to
    read, mutate and publish independently, so whichever replaced last silently
    dropped the other's fields — a finished run could lose its usage totals to a
    concurrent provenance patch.
    """
    from garuda.core.session_publication import publication_cycle

    with publication_cycle(meta_path, initializing=initializing) as cycle:
        if cycle is not None:
            meta = cycle.read()
            meta.update(updates)
            meta.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
            cycle.write(meta)
            return
    with _meta_lock(meta_path):
        # A policy can be installed after the first selector read. The
        # installer owns this same sidecar lock until registry publication;
        # recheck under it so a stale legacy decision cannot publish metadata.
        from garuda.core.session_publication import _policy
        from garuda.runtime.strict_store import StorageUnavailable

        if _policy(meta_path) is not None:
            raise StorageUnavailable("session publication policy changed; retry")
        meta: dict = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                # An already-corrupt meta.json shouldn't take the run down with
                # it; rebuild from the updates rather than propagating.
                logger.warning("Overwriting unparseable meta at %s", meta_path)
                meta = {}
        meta.update(updates)
        meta.setdefault("updated_at", datetime.now(timezone.utc).isoformat())
        _atomic_write_text(meta_path, json.dumps(meta, indent=2, default=str))


def message_to_dict(message: Message) -> dict:
    payload: dict = {"role": message.role.value, "content": message.content}
    if message.name:
        payload["name"] = message.name
    if message.tool_call_id:
        payload["tool_call_id"] = message.tool_call_id
    if message.tool_calls:
        payload["tool_calls"] = [
            {"id": c.id, "name": c.name, "arguments": c.arguments} for c in message.tool_calls
        ]
    if message.metadata:
        payload["metadata"] = message.metadata
    return payload


def message_from_dict(payload: dict) -> Message:
    tool_calls = None
    if payload.get("tool_calls"):
        tool_calls = [
            ToolCall(id=c["id"], name=c["name"], arguments=c.get("arguments", {}))
            for c in payload["tool_calls"]
        ]
    return Message(
        role=Role(payload["role"]),
        content=payload.get("content", ""),
        name=payload.get("name"),
        tool_call_id=payload.get("tool_call_id"),
        tool_calls=tool_calls,
        metadata=payload.get("metadata", {}),
    )


@dataclass
class SessionMeta:
    session_id: str
    task: str
    model: str
    agent: str
    workspace: str
    status: str  # running | success | failed
    created_at: str
    updated_at: str
    turns: int = 0

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "task": self.task,
            "model": self.model,
            "agent": self.agent,
            "workspace": self.workspace,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "turns": self.turns,
        }



def project_root(path: str | Path) -> str:
    """The canonical root of the project ``path`` belongs to.

    Symlinks are resolved, and a linked Git worktree maps to its main
    repository's root (through ``.git`` -> ``gitdir`` -> ``commondir``), so every
    checkout of one repository is one project. Invalid or unreadable Git
    metadata is skipped. A non-Git path is its own root.
    Never runs ``git``.
    """
    current = Path(path).expanduser().resolve()
    for candidate in (current, *current.parents):
        root = git_checkout_root(candidate)
        if root is not None:
            return str(root)
    return str(current)


def _finished_state(result: AgentResult) -> dict:
    from garuda.runtime.session_state import finished

    return finished(
        success=bool(result.success),
        completion_gate=(result.metadata or {}).get("completion_gate"),
    )


class SessionLimitError(ValueError):
    """A session list ``limit`` that is not an integer >= 1."""


def validate_session_limit(value) -> int:
    """Return ``value`` as a session list limit, or raise ``SessionLimitError``.

    Only a real integer >= 1 is accepted: booleans, strings, floats, zero and
    negative numbers are refused rather than coerced, so the CLI, JSON-RPC and
    the store agree on one rule. ``None`` ("no limit") is handled by callers.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise SessionLimitError(f"limit must be an integer >= 1, got {value!r}")
    if value < 1:
        raise SessionLimitError(f"limit must be an integer >= 1, got {value}")
    return value


def session_limit_arg(text: str) -> int:
    """argparse ``type`` for a session ``--limit``: an integer >= 1, else usage exit 2."""
    import argparse

    try:
        value = int(text, 10)
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be an integer >= 1, got {text!r}") from None
    try:
        return validate_session_limit(value)
    except SessionLimitError as exc:
        raise argparse.ArgumentTypeError(str(exc).removeprefix("limit ")) from None


class UnreadableSession(Exception):
    """A session directory whose ``meta.json`` exists but cannot be read or parsed.

    Deliberately not a ``ValueError``: listing skips these quietly, while a
    malformed-but-parsed record is a ``ValueError`` its strict callers refuse.
    """


class SessionStore:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root else default_sessions_root()

    def session_dir(self, session_id: str) -> Path:
        # Validated here because this is the single chokepoint every on-disk path
        # (meta, messages, events) is derived from.
        return self.root / validate_session_ref(session_id)

    def events_path(self, session_id: str) -> Path:
        return self.session_dir(session_id) / "events.jsonl"

    def protect_publication(self, session_id: str, *, kind: str = "flow-verification") -> None:
        """Require durable, fail-closed metadata before this session begins."""
        from garuda.core.session_publication import protect_session

        protect_session(self.session_dir(session_id) / "meta.json", kind=kind)

    def begin(
        self,
        session_id: str,
        task: str,
        model: str,
        agent: str,
        workspace: str,
        *,
        runtime_segment: RuntimeSegment | None = None,
        name: str | None = None,
    ) -> Path:
        """Create the session directory and initial meta; returns the events path
        for EventStore.attach_persistence().

        ``runtime_segment`` starts the session as a unified document whose
        only tenure is that runtime (an external-runtime run has no native
        tenure to migrate); without it the meta stays legacy-shaped and
        `ensure_unified` later records the native segment.
        """
        directory = self.session_dir(session_id)
        existing: dict = {}
        if (directory / "meta.json").is_file():
            try:
                existing = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = {}
        identity_fields = self._identity_fields(session_id, workspace, task, name, existing)
        directory.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).isoformat()
        meta = SessionMeta(
            session_id=session_id,
            task=task,
            model=model,
            agent=agent,
            workspace=workspace,
            status="running",
            created_at=now,
            updated_at=now,
        )
        # Locked + atomic like every other meta write: a plain write_text here let a
        # concurrent list_sessions read a half-created document.
        document = {**meta.to_dict(), **identity_fields}
        if not existing.get("state"):
            from garuda.runtime.ownership import current_owner
            from garuda.runtime.session_state import started

            document["state"] = started(current_owner().to_dict())
        else:
            document["state"] = existing["state"]
        if runtime_segment is not None:
            document.update(
                {
                    "schema_version": SESSION_SCHEMA_VERSION,
                    "runtime_segments": [runtime_segment.to_dict()],
                    "baseline": {},
                    "handoff": {"state": "none", "attempts": 0},
                }
            )
        merge_meta(directory / "meta.json", document, initializing=True)
        return self.events_path(session_id)

    def _identity_fields(
        self, session_id: str, workspace: str, task: str, name: str | None, existing: dict
    ) -> dict:
        """Project id and name for a new session; a second ``begin`` keeps them.

        Raises :class:`~garuda.core.project_identity.ProjectKeyMissing` rather
        than inventing a new key when identities already exist.
        """
        from garuda.core.project_identity import allocate_name, project_identity

        if existing.get("project_id") and existing.get("name"):
            return {
                k: existing[k]
                for k in ("project_id", "project_path", "project_fs_id", "name")
                if k in existing
            }
        identity = project_identity(self.root, workspace)
        allocated = allocate_name(
            self.root, identity.project_id, session_id, wanted=name, task=task
        )
        return {
            "project_id": identity.project_id,
            "project_path": identity.path,
            "project_fs_id": identity.fs_id,
            "name": allocated,
        }

    def checkpoint_messages(self, session_id: str, messages: list[Message]) -> None:
        """Atomically persist the current message list mid-run.

        Called each turn so a crashed/killed session is still resumable from its
        last completed turn (previously messages.json was written only at finish(),
        so any interrupted run was unresumable despite the crash-safe event log).
        """
        directory = self.session_dir(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            directory / "messages.json",
            json.dumps([message_to_dict(m) for m in messages], indent=2, default=str),
        )

    def checkpoint_artifact_inheritance(self, session_id: str, record: dict) -> None:
        """Publish the resume owner's bounded lineage facts independently of messages."""
        from garuda.core.artifact_read_model import validate_artifact_inheritance

        checked = validate_artifact_inheritance(record, session_id)
        if checked is None:
            raise ValueError("invalid artifact inheritance record")
        _atomic_write_text(self.session_dir(session_id) / "artifact-inheritance.json",
                           json.dumps(checked, ensure_ascii=False, allow_nan=False, separators=(",", ":")))

    def checkpoint_state(self, session_id: str, state: dict) -> None:
        """Atomically persist the run's working state alongside its messages.

        The transcript alone does not carry it: after a compaction the card *is* the
        record of which files were touched and which checks passed, so a resume that
        restored only messages would come back having forgotten its own work.
        """
        directory = self.session_dir(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            directory / "state.json", json.dumps(state, indent=2, default=str)
        )

    def load_state(self, session_id: str) -> dict:
        """The persisted working state, or {} when a session has none."""
        path = self.session_dir(session_id) / "state.json"
        if not path.exists():
            return {}
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("Unreadable working state for session %s", session_id)
            return {}
        return loaded if isinstance(loaded, dict) else {}

    def finish(self, session_id: str, result: AgentResult) -> None:
        """Persist the final message state and update meta."""
        directory = self.session_dir(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(
            directory / "messages.json",
            json.dumps([message_to_dict(m) for m in result.messages], indent=2, default=str),
        )
        updates = {
            "session_id": session_id,
            "status": "success" if result.success else "failed",
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "turns": result.turns,
            "final_message": result.final_message[:2000],
            "usage": result.metadata.get("usage", {}),
            "state": _finished_state(result),
        }
        # `metrics`, `mode` and `acceptance` were computed on every run and then
        # dropped here, so a finished run read back off disk had no latency figures
        # and no record of which posture produced it — the event log was the only
        # copy, and answering "how long did that run take" meant parsing its JSONL.
        # Copied only when present: `bare_result` carries no acceptance, and a
        # hand-written or older result may carry none of them. Absent beats null.
        for key in ("mode", "metrics", "acceptance"):
            value = result.metadata.get(key)
            if value is not None:
                updates[key] = value
        self.update_meta(session_id, updates)

    def update_meta(self, session_id: str, updates: dict) -> None:
        """Merge fields into this session's meta under an exclusive lock."""
        merge_meta(self.session_dir(session_id) / "meta.json", updates)

    def mutate_meta(self, session_id: str, mutate) -> dict:
        """Read-modify-write this session's meta inside one lock hold.

        ``update_meta`` merges keys under the lock but callers that must derive
        the new value from the current one (appending to a list, flipping one
        record) would otherwise read outside it and drop a concurrent append.
        ``mutate`` receives the current document and returns the keys to
        replace; it must not touch the store itself (the lock is not
        re-entrant). Unlike ``merge_meta``, a missing or unparseable meta fails
        instead of being rebuilt — these writers are recovery evidence. The
        lock is the same best-effort sidecar `flock` as ``merge_meta``: where
        locking is unavailable it degrades to an unlocked write, so concurrent
        writers from different processes are serialized only where `flock` works.
        """
        meta_path = self.session_dir(session_id) / "meta.json"
        from garuda.core.session_publication import publication_cycle

        with publication_cycle(meta_path) as cycle:
            if cycle is not None:
                meta = cycle.read()
                meta.update(mutate(dict(meta)))
                meta["updated_at"] = datetime.now(timezone.utc).isoformat()
                cycle.write(meta)
                return meta
        with _meta_lock(meta_path):
            from garuda.core.session_publication import _policy
            from garuda.runtime.strict_store import StorageUnavailable

            if _policy(meta_path) is not None:
                raise StorageUnavailable("session publication policy changed; retry")
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if not isinstance(meta, dict):
                raise ValueError(f"session {session_id} meta is not a mapping")
            updates = mutate(dict(meta))
            meta.update(updates)
            meta["updated_at"] = datetime.now(timezone.utc).isoformat()
            _atomic_write_text(meta_path, json.dumps(meta, indent=2, default=str))
        return meta

    def load_unified(self, session_id: str) -> UnifiedSession:
        """Validate this session's meta as a unified session (issue #13).

        Legacy sessions migrate in memory; the file is never modified here.
        """
        return _load_unified_session(self.load_meta(session_id))

    def ensure_unified(self, session_id: str) -> UnifiedSession:
        """Publish the unified document for a legacy session, then validate it.

        Already-unified sessions are returned untouched. The migrated document
        goes through the atomic locked meta path, so a failed write leaves the
        original file readable.
        """
        meta = self.load_meta(session_id)
        if meta.get("schema_version") == SESSION_SCHEMA_VERSION:
            return _load_unified_session(meta)
        self.update_meta(session_id, migrate_legacy_meta(meta))
        return _load_unified_session(self.load_meta(session_id))

    def attach_runtime_segment(self, session_id: str, segment: RuntimeSegment) -> None:
        """Append a runtime segment, migrating legacy sessions first."""
        meta = self.load_meta(session_id)
        if meta.get("schema_version") is None:
            meta = migrate_legacy_meta(meta)
        segments = list(meta.get("runtime_segments", []))
        segments.append(segment.to_dict())
        self.update_meta(session_id, {**meta, "runtime_segments": segments})

    def update_active_runtime_segment(self, session_id: str, segment: RuntimeSegment) -> None:
        """Replace only the active segment after its runtime has started.

        A child identity is valid only when its runtime identity, agent session,
        and authority snapshot are persisted together.  Replacing a historical
        segment would rewrite an already-audited tenure, so it is refused.
        """
        unified = self.load_unified(session_id)
        if unified.active.runtime_id != segment.runtime_id:
            raise ValueError(
                f"active runtime is {unified.active.runtime_id!r}, not {segment.runtime_id!r}"
            )
        segments = [item.to_dict() for item in unified.segments]
        segments[-1] = segment.to_dict()
        self.update_meta(session_id, {"runtime_segments": segments})

    def record_handoff(
        self,
        session_id: str,
        *,
        state: str,
        attempts: int = 0,
        active_segment: RuntimeSegment | None = None,
        session_updates: dict | None = None,
        **extra,
    ) -> None:
        """Record handoff transaction state. Unknown states fail closed.

        With ``active_segment`` the same locked meta write appends that
        segment as the session's new active runtime, so an ownership move and
        the handoff state it records can never be observed apart.
        ``session_updates`` are top-level meta fields (e.g. the settled status)
        merged in that same write as the handoff record.
        """
        if state not in HANDOFF_STATES:
            raise ValueError(f"Unknown handoff state {state!r}")
        if not isinstance(attempts, int) or attempts < 0:
            raise ValueError("Handoff attempts must be >= 0")
        if session_updates is not None:
            if active_segment is not None:
                raise ValueError("session_updates cannot accompany an ownership move")
            if "handoff" in session_updates:
                raise ValueError("session_updates cannot replace the handoff record")
        handoff = {"state": state, "attempts": attempts, **extra}
        if active_segment is None:
            self.update_meta(session_id, {**(session_updates or {}), "handoff": handoff})
            return

        def _move(meta: dict) -> dict:
            if meta.get("schema_version") is None:
                meta = migrate_legacy_meta(meta)
            segments = list(meta.get("runtime_segments", []))
            segments.append(active_segment.to_dict())
            return {
                "schema_version": meta["schema_version"],
                "runtime_segments": segments,
                "baseline": meta.get("baseline", {}),
                "handoff": handoff,
            }

        self.mutate_meta(session_id, _move)

    def record_baseline(self, session_id: str, baseline: dict) -> None:
        """Record the workspace baseline (commit, dirty fingerprint)."""
        if not isinstance(baseline, dict):
            raise ValueError("Workspace baseline must be a mapping")
        self.update_meta(session_id, {"baseline": dict(baseline)})

    def advance_event_cursor(self, session_id: str, cursor: int) -> None:
        """Advance the active segment's event cursor. Never regresses."""
        if not isinstance(cursor, int) or cursor < 0:
            raise ValueError("Event cursor must be >= 0")
        unified = self.load_unified(session_id)
        if cursor < unified.active.event_cursor:
            raise ValueError(
                f"Event cursor cannot regress ({unified.active.event_cursor} -> {cursor})"
            )
        segments = [s.to_dict() for s in unified.segments]
        segments[-1]["event_cursor"] = cursor
        self.update_meta(session_id, {"runtime_segments": segments})

    def load_messages(self, session_id: str) -> list[Message]:
        path = self.session_dir(session_id) / "messages.json"
        try:
            path.lstat()
        except FileNotFoundError:
            raise FileNotFoundError(
                f"Session {session_id} has no saved messages at {path}."
            ) from None
        from garuda.core.session_records import parse_json_value, read_bytes

        values = parse_json_value(read_bytes(self, Path(session_id) / "messages.json", limit=None))
        if not isinstance(values, list):
            raise ValueError("saved messages must be a JSON list")
        return [message_from_dict(value) for value in values]

    def load_meta(self, session_id: str, *, wait: bool = True) -> dict:
        """The session's metadata. ``wait=False`` never waits on a protected session's
        metadata lock: a held lock raises ``session_publication.MetadataBusy``."""
        path = self.session_dir(session_id) / "meta.json"
        from garuda.config_sources import record_source
        from garuda.core.session_publication import publication_cycle

        with publication_cycle(path, wait=wait) as cycle:
            if cycle is not None:
                document = cycle.read()
                record_source(path, cycle.raw)
                return document
        raw = path.read_bytes()
        record_source(path, raw)
        return json.loads(raw)

    def _in_project(self, meta: dict, project_id: str, project_path: str) -> bool:
        """Whether a session belongs to the project (legacy sessions by path)."""
        if meta.get("project_id"):
            return meta["project_id"] == project_id
        recorded = meta.get("workspace")
        return (
            isinstance(recorded, str)
            and os.path.isabs(recorded)
            and project_root(recorded) == project_path
        )

    def _resolution_identity(self, workspace: str | Path, *, read_only: bool = False):
        """Resolve project membership; inspection neither allocates nor probes Git."""
        from garuda.core.project_identity import ProjectIdentity, existing_project_id, project_identity

        if read_only:
            return ProjectIdentity(existing_project_id(self.root, workspace), project_root(workspace), "")
        return project_identity(self.root, workspace)

    def _latest_in_project(self, workspace: str | Path, *, read_only: bool = False,
                           kind: str | None = None) -> str:
        identity = self._resolution_identity(workspace, read_only=read_only)
        everything = self.list_sessions(limit=None)
        if kind is not None:
            everything = [meta for meta in everything if meta.get("kind") == kind]
        for meta in everything:
            if self._in_project(meta, identity.project_id, identity.path):
                return meta["session_id"]
        if everything:
            raise FileNotFoundError(
                f"No saved session for this project ({identity.path}); {len(everything)} "
                "session(s) belong to other projects or recorded no workspace. "
                "Pass --all-projects to resume the newest one anywhere."
            )
        raise FileNotFoundError("No saved sessions to resume.")

    def list_sessions(self, limit: int | None = 20, *,
                      unreadable: list[str] | None = None) -> list[dict]:
        """Saved sessions, newest first; ``limit=None`` returns every session.

        A numeric ``limit`` must be an integer >= 1 (see ``validate_session_limit``):
        a negative slice would silently drop the oldest sessions and ``0`` would
        report that none exist.

        A session whose ``meta.json`` cannot be read is skipped. One that parses
        but is malformed (not a mapping, or a non-string ``updated_at``) raises
        ``ValueError`` by default, because callers that select by order
        (``latest``, recovery) must not invent one. A display caller passes an
        ``unreadable`` list instead: then every unreadable or malformed session,
        and one with no string ``session_id`` (a row nobody could address),
        is skipped and its directory name appended, so one bad record cannot
        hide the rest and the reader can still say how many were left out.
        """
        if limit is not None:
            limit = validate_session_limit(limit)
        if not self.root.exists():
            return []
        metas: list[dict] = []
        for directory in self.root.iterdir():
            try:
                meta = self.listed_meta(directory.name)
            except FileNotFoundError:
                continue
            except UnreadableSession:
                if unreadable is not None:
                    unreadable.append(directory.name)
                continue
            except ValueError:
                if unreadable is None:
                    raise
                unreadable.append(directory.name)
                continue
            if unreadable is not None and not (isinstance(meta.get("session_id"), str)
                                               and meta["session_id"]):
                # A display row needs an id to address; one without is left out and counted.
                unreadable.append(directory.name)
                continue
            metas.append(meta)
        metas.sort(key=lambda m: m.get("updated_at", ""), reverse=True)
        return metas if limit is None else metas[:limit]

    def listed_meta(self, session_id: str, *, wait: bool = True) -> dict:
        """One session's metadata as ``list_sessions`` admits it.

        ``FileNotFoundError`` when the directory holds no ``meta.json`` (not a
        session), :class:`UnreadableSession` when it cannot be read or parsed,
        and ``ValueError`` when it parses but is not a listable record. With
        ``wait=False`` a held metadata lock raises ``MetadataBusy`` unchanged.
        """
        from garuda.core.session_publication import MetadataBusy
        from garuda.runtime.strict_store import StorageError

        try:
            mode = os.stat(self.root / session_id / "meta.json").st_mode
        except (FileNotFoundError, NotADirectoryError):
            raise FileNotFoundError(session_id) from None
        except OSError as exc:  # e.g. a session directory this user cannot enter
            raise UnreadableSession(f"Session {session_id} metadata is unreadable") from exc
        if not stat.S_ISREG(mode):
            raise FileNotFoundError(session_id)
        try:
            # The keyword only when asked: subclasses with their own read keep working.
            meta = self.load_meta(session_id) if wait else self.load_meta(session_id, wait=False)
        except MetadataBusy:
            raise
        except (OSError, ValueError, StorageError) as exc:
            raise UnreadableSession(f"Session {session_id} metadata is unreadable") from exc
        if not isinstance(meta, dict):
            raise ValueError(f"Session {session_id} metadata must be a mapping")
        if not isinstance(meta.get("updated_at", ""), str):
            raise ValueError(f"Session {session_id} updated_at must be a string")
        return meta

    def resolve(
        self,
        session_ref: str,
        *,
        workspace: str | Path | None = None,
        all_projects: bool = False,
        read_only: bool = False,
        kind: str | None = None,
    ) -> str:
        """Resolve a full id, a session name, a unique prefix or 'latest'.

        With ``workspace``, names, prefixes and ``latest`` are looked up within
        that project (by opaque project id; linked worktrees and symlinked
        paths are the same project; legacy sessions by recorded path).
        ``all_projects`` searches every project; a full id always resolves.
        Sessions that recorded no absolute workspace and no project id are
        never a project's ``latest``.
        ``read_only`` uses only the existing project key and never allocates or
        repairs it; full IDs retain their explicit cross-project meaning.
        ``kind`` makes ``latest`` the newest session of that kind (``"flow"``).

        Raises ``ValueError`` for a ref that is not a bare id — refs can arrive
        from remote clients via the server's ``resume`` param — or an unsafe
        name marker. Missing markers still permit fallback to ID prefixes.
        """
        if session_ref == "latest":
            if workspace is None or all_projects:
                sessions = self.list_sessions(limit=1 if kind is None else None)
                if kind is not None:
                    sessions = [meta for meta in sessions if meta.get("kind") == kind]
                if not sessions:
                    raise FileNotFoundError("No saved sessions to resume.")
                return sessions[0]["session_id"]
            return self._latest_in_project(workspace, read_only=read_only, kind=kind)
        validate_session_ref(session_ref)
        if self.session_dir(session_ref).is_dir():
            return session_ref
        scoped = workspace is not None and not all_projects
        identity = None
        if scoped:
            from garuda.core.project_identity import session_for_name

            identity = self._resolution_identity(workspace, read_only=read_only)
            named = session_for_name(self.root, identity.project_id, session_ref)
            if named and self.session_dir(named).is_dir():
                return named
        if self.root.exists():
            matches = [
                d.name
                for d in self.root.iterdir()
                if not d.name.startswith(".") and d.name.startswith(session_ref)
            ]
            if identity is not None:
                matches = [
                    m for m in matches
                    if (self.session_dir(m) / "meta.json").is_file()
                    and self._in_project(self.load_meta(m), identity.project_id, identity.path)
                ]
            if len(matches) == 1:
                return matches[0]
            if len(matches) > 1:
                raise ValueError(f"Ambiguous session prefix {session_ref!r}: {matches}")
        raise FileNotFoundError(f"No session found for {session_ref!r}")
