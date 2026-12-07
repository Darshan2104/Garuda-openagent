import json
import logging
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: Where a nested run's event log goes, relative to its parent's log.
#:
#: Lives here rather than in ``core/subagent.py`` — its writer — because its reader is the
#: dashboard, and importing ``subagent`` for one string would drag the whole toolkit
#: registry into a module that only reads files.
SUBAGENT_LOG_DIR = "subagents"


class EventType(str, Enum):
    USER_MESSAGE = "user_message"
    MODEL_RESPONSE = "model_response"
    # A model call that raised: its known usage and unknown coverage only. Kept
    # apart from MODEL_RESPONSE, whose readers treat each one as a real response.
    MODEL_CALL_FAILED = "model_call_failed"
    # The digest of the system message actually sent, recorded whenever it
    # changes (H.2): runtime blocks make it differ from the static prompt.
    SYSTEM_PROMPT = "system_prompt"
    OUTPUT_VALIDATION = "output_validation"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    PERMISSION_ASK = "permission_ask"
    VERIFICATION = "verification"
    SUMMARIZATION = "summarization"
    SESSION_START = "session_start"
    SESSION_END = "session_end"
    ENVIRONMENT_SNAPSHOT = "environment_snapshot"
    ENVIRONMENT_UNAVAILABLE = "environment_unavailable"
    BUDGET = "budget"
    SIDE_EFFECTS = "side_effects"
    CONTRACT = "contract"
    TURN_METRICS = "turn_metrics"
    COLLECTION = "collection"
    EDITING_WORKER = "editing_worker"
    MODEL_FALLBACK = "model_fallback"
    ADVISOR = "advisor"
    REMINDER = "reminder"
    # The repeat guard steered, blocked or stopped an identical repeated failure
    # (core/repeat_guard.py). ``action`` says which.
    REPEATED_FAILURE = "repeated_failure"


class EventStore:
    def __init__(
        self,
        session_id: str | None = None,
        persist_path: str | Path | None = None,
        on_append: Callable[[dict[str, Any]], None] | None = None,
        model_binding_role: str | None = None,
        call_purpose: str | None = None,
        model_name: str | None = None,
    ):
        self.session_id = session_id or str(uuid.uuid4())
        self._events: list[dict[str, Any]] = []
        self._persist_path: Path | None = None
        # Set by the native runtime before its driver; copied at run preparation.
        self.runtime_tenure: dict | None = None
        # Native phases sharing this store also share their reminder budgets.
        self.reminder_run: Any = None
        # Optional subscriber invoked after each append. Lets a live tracer (or
        # any observer) react to events without the agent loop knowing. It is
        # always wrapped in try/except and can never break appends.
        self._on_append = on_append
        #: Observers called as ``fn(event, store)`` after every append (the usage ledger).
        #: A child run's store inherits its parent's (see ``inherit_observers``).
        self._observers: list[Callable[[dict[str, Any], "EventStore"], None]] = []
        self.model_binding_role = model_binding_role
        self.call_purpose = call_purpose
        self.model_name = model_name
        if persist_path:
            self.attach_persistence(persist_path)

    def attach_persistence(self, path: str | Path) -> None:
        """Append every future event to a JSONL file so crashes keep the trail."""
        self._persist_path = Path(path)
        self._persist_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def persist_path(self) -> Path | None:
        """Where events are being appended, or ``None`` if nothing is persisting them.

        Read-only and public so a nested run can place its own log *beside* its parent's
        without being told where that is. ``SubagentRunner`` is the caller: it holds the
        parent store and needs a sibling path, and deriving one from a re-guessed sessions
        root would break the rule that ``config/agent_home.py`` decides layout.
        """
        return self._persist_path

    def append(self, event_type: EventType, payload: dict[str, Any]) -> None:
        if event_type in (EventType.MODEL_RESPONSE, EventType.MODEL_CALL_FAILED):
            payload = dict(payload)
            if self.model_binding_role is not None:
                payload.setdefault("model_binding_role", self.model_binding_role)
            if self.call_purpose is not None:
                payload.setdefault("call_purpose", self.call_purpose)
            if self.model_name is not None:
                payload.setdefault("model", self.model_name)
        event = {
            "type": event_type.value,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "session_id": self.session_id,
            "payload": payload,
        }
        self._events.append(event)
        if self._persist_path:
            try:
                with self._persist_path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, default=str) + "\n")
            except OSError:
                # Don't let a full/again-unwritable disk break the run, but surface
                # it once so a silently-stopped trajectory isn't a mystery.
                logger.warning("Failed to persist event to %s", self._persist_path, exc_info=True)
        for observer in self._observers:
            try:
                observer(event, self)
            except Exception:
                logger.debug("event observer failed", exc_info=True)
        if self._on_append is not None:
            try:
                self._on_append(event)
            except Exception:
                # Observers must never break the event trail.
                pass

    def add_observer(self, observer: Callable[[dict[str, Any], "EventStore"], None]) -> None:
        if observer not in self._observers:
            self._observers.append(observer)

    def inherit_observers(self, parent: "EventStore") -> None:
        for observer in parent._observers:
            self.add_observer(observer)

    def get_all(self) -> list[dict[str, Any]]:
        return list(self._events)

    def get_since(self, cursor: int) -> list[dict[str, Any]]:
        """Events appended after ``cursor`` (an index into the event list).

        Enables cursor-based incremental polling: a client passes back the cursor
        returned last time to receive only newly-appended events.
        """
        if cursor < 0:
            cursor = 0
        return list(self._events[cursor:])

    def count(self) -> int:
        return len(self._events)

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # default=str mirrors append(): payloads may carry datetime/Path/exception
        # objects that are not natively JSON-serializable. Without it, save() would
        # crash on exactly the events the incremental append path persisted fine.
        lines = [json.dumps(event, default=str) for event in self._events]
        target.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    @classmethod
    def load(cls, path: str | Path) -> "EventStore":
        store = cls()
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        for lineno, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                store._events.append(json.loads(line))
            except json.JSONDecodeError:
                # A crash mid-write can leave a torn final line; skip it rather than
                # making the whole crash-safe trajectory unreadable.
                logger.warning("Skipping malformed event on line %d of %s", lineno, path)
        if store._events:
            store.session_id = store._events[0].get("session_id", store.session_id)
        return store
