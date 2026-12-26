"""Tell a person when a flow finishes, stops, is quarantined or waits (#1048).

Off unless the user-level ``settings.yaml`` has a ``notify`` entry::

    notify:
      command: [notify-send, Garuda]   # argv list, run without a shell
      webhook: https://ntfy.sh/topic   # http(s); POSTed as JSON
      timeout_sec: 10                  # per sink, 1..60

The setting is read from the global settings file only (``GARUDA_GLOBAL_SETTINGS``
or the agent home), never from a project file, and never through the
configuration capture that checked flows fingerprint.

Each event is claimed once per key ``(flow, event, step, attempt, stop code or
approval id)`` by creating ``<flow session>/flow/notify/<event>--<digest>.json``
exclusively, so a ``flow resume`` or a restart that publishes the same state
again sends nothing. Delivery runs on its own thread with a bounded timeout per
sink; a failed or slow sink is recorded in that file and never retried, and it
never changes the flow (at most once).

The payload carries identifiers only: never task text, agent text, stop
messages or file contents. The webhook URL is a secret: it is never written to
the record, the payload or a log line.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

SETTINGS_KEY = "notify"
_FIELDS = ("command", "webhook", "timeout_sec")
DEFAULT_TIMEOUT = 10
MAX_TIMEOUT = 60
#: The payload's version and its exact keys (documented in run-watch-resume.md).
PAYLOAD_VERSION = 1
PAYLOAD_KEYS = ("version", "event", "flow_id", "flow_name", "step", "attempt", "stop_code",
                "flow_state", "at", "started_at", "show")
#: Stop codes that mean "the flow is waiting for a person or a clock": each is sent
#: as its own event instead of ``flow.stopped``. A later waiting stop is added here.
WAITING_STOPS = frozenset({"flow.quota_wait", "flow.infra_wait", "flow.signoff_wait"})
FINISHED, STOPPED, QUARANTINED = "flow.finished", "flow.stopped", "flow.quarantined"
APPROVAL_PARKED, TEST = "flow.approval_parked", "notify.test"
_ERROR_LIMIT = 300
_threads: set[threading.Thread] = set()
_threads_lock = threading.Lock()


@dataclass(frozen=True)
class Settings:
    command: tuple[str, ...] | None
    webhook: str | None
    timeout_sec: float

    @property
    def sinks(self) -> tuple[str, ...]:
        return tuple(name for name, value in (("command", self.command),
                                              ("webhook", self.webhook)) if value)


def parse_notify_settings(raw) -> Settings | None:
    """Validate the global ``notify`` entry; ``None`` (absent or null) means off."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("must be a mapping with command and/or webhook")
    unknown = sorted(str(k) for k in raw if k not in _FIELDS)
    if unknown:
        raise ValueError(f"unknown key(s) {', '.join(unknown)}; use {', '.join(_FIELDS)}")
    command = raw.get("command")
    if command is not None:
        if (not isinstance(command, list) or not command
                or not all(isinstance(part, str) and part for part in command)):
            raise ValueError("command must be a non-empty list of strings (argv, no shell)")
        command = tuple(command)
    webhook = raw.get("webhook")
    if webhook is not None:
        if not isinstance(webhook, str):
            raise ValueError("webhook must be an http(s) URL")
        parts = urllib.parse.urlsplit(webhook)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("webhook must be an http(s) URL")
    if not command and not webhook:
        raise ValueError("set command, webhook or both")
    timeout = raw.get("timeout_sec", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) \
            or not 1 <= timeout <= MAX_TIMEOUT:
        raise ValueError(f"timeout_sec must be a number in [1, {MAX_TIMEOUT}]")
    return Settings(command, webhook, float(timeout))


def _read_raw():
    """The global ``notify`` value; a plain read outside the source capture."""
    import yaml

    from garuda.config.agent_home import global_settings_path

    path = Path(global_settings_path())
    if not path.is_file():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("global settings must be a mapping")
    return data.get(SETTINGS_KEY)


def load_settings(*, strict: bool = False) -> Settings | None:
    """The configured notify settings, or ``None`` when off.

    On a flow's path (``strict=False``) an unreadable or invalid entry is off
    with a warning; ``garuda doctor`` and ``garuda notify test`` use ``strict``.
    """
    if strict:
        return parse_notify_settings(_read_raw())
    try:
        return parse_notify_settings(_read_raw())
    except Exception as exc:
        logger.warning("notify: ignored an invalid notify setting: %s", _bounded(exc, None))
        return None


def event_for(flow_state, stop_code) -> tuple[str, str | None] | None:
    """``(event, stop code)`` for a published flow state, or ``None`` (not notified)."""
    if flow_state == "completed":
        return FINISHED, None
    if flow_state == "quarantined":
        return QUARANTINED, stop_code
    if flow_state == "stopped":
        return (stop_code if stop_code in WAITING_STOPS else STOPPED), stop_code
    if flow_state == "interrupted":
        from garuda.flows.engine import INTERRUPTED_STOP

        return STOPPED, stop_code or INTERRUPTED_STOP
    return None


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _bounded(error, settings: Settings | None) -> str:
    text = " ".join(str(error).split())
    if settings is not None and settings.webhook:
        text = text.replace(settings.webhook, "<webhook>")
        host = urllib.parse.urlsplit(settings.webhook).netloc
        if host:
            text = text.replace(host, "<webhook>")
    text = re.sub(r"https?://\S+", "<url>", text)
    return text[:_ERROR_LIMIT]


def _flow_meta(store, flow_session: str) -> dict:
    try:
        meta = store.load_meta(flow_session)
    except Exception:
        return {}
    return meta if isinstance(meta, dict) else {}


def latest_attempt(store, flow_session: str, step: str | None) -> int | None:
    """The step's newest journalled attempt, or ``None``."""
    if not step:
        return None
    from garuda.flows.engine import journal

    try:
        attempts = [entry["attempt"] for entry in journal(store, flow_session)
                    if entry.get("step") == step and type(entry.get("attempt")) is int]
    except Exception:
        return None
    return max(attempts) if attempts else None


def _launched(store, flow_session: str) -> int:
    from garuda.flows.engine import journal

    try:
        return sum(1 for entry in journal(store, flow_session) if entry.get("event") == "intent")
    except Exception:
        return 0


def payload(event: str, flow_session: str, *, flow_name=None, step=None, attempt=None,
            stop_code=None, flow_state=None, started_at=None) -> dict:
    return {"version": PAYLOAD_VERSION, "event": event, "flow_id": flow_session,
            "flow_name": flow_name, "step": step, "attempt": attempt, "stop_code": stop_code,
            "flow_state": flow_state, "at": _now(), "started_at": started_at,
            "show": f"garuda flow show {flow_session}"}


def _claim(directory: Path, name: str, record: dict) -> Path | None:
    """Create the event's record exclusively; ``None`` when it was already sent."""
    directory.mkdir(mode=0o700, exist_ok=True)
    path = directory / name
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(record, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    return path


def emit(store, flow_session: str, event: str, *, step=None, attempt=None, stop_code=None,
         flow_state=None, extra_key: str | None = None,
         settings: Settings | None = None) -> bool:
    """Send ``event`` for a flow once; ``True`` when this call claimed it. Never raises.

    With notify off this returns before touching any file or starting a thread.
    """
    try:
        settings = settings if settings is not None else load_settings()
        if settings is None:
            return False
        meta = _flow_meta(store, flow_session)
        flow = meta.get("flow") if isinstance(meta.get("flow"), dict) else {}
        # The number of launched attempts so far separates a genuine later stop at
        # the same place from the same stop published again by a resume.
        key = [flow_session, event, step, attempt, extra_key or stop_code,
               _launched(store, flow_session)]
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:24]
        body = payload(event, flow_session, flow_name=flow.get("name"), step=step,
                       attempt=attempt, stop_code=stop_code, flow_state=flow_state,
                       started_at=meta.get("created_at"))
        directory = Path(store.session_dir(flow_session)) / "flow" / "notify"
        path = _claim(directory, f"{event}--{digest}.json",
                      {"event": event, "step": step, "attempt": attempt, "stop_code": stop_code,
                       "claimed_at": body["at"], "deliveries": None})
        if path is None:
            return False
        thread = threading.Thread(target=_deliver_and_record, args=(settings, body, path),
                                  name=f"garuda-notify-{event}", daemon=False)
        with _threads_lock:
            _threads.add(thread)
        thread.start()
        return True
    except Exception as exc:
        logger.warning("notify: %s for flow %s was not sent: %s", event, flow_session,
                       _bounded(exc, settings if isinstance(settings, Settings) else None))
        return False


def approval_parked(store, session_id: str, approval_id: str) -> bool:
    """A step session of a flow parked an approval: notify its flow. Never raises."""
    try:
        if store is None or not session_id:
            return False
        settings = load_settings()
        if settings is None:
            return False
        linked = _flow_meta(store, session_id).get("flow_step")
        if not isinstance(linked, dict) or not isinstance(linked.get("flow_session"), str):
            return False
        return emit(store, linked["flow_session"], APPROVAL_PARKED, step=linked.get("step"),
                    attempt=linked.get("attempt"), flow_state="running",
                    extra_key=str(approval_id), settings=settings)
    except Exception:
        return False


def deliver(settings: Settings, body: dict) -> list[dict]:
    """Send ``body`` to every sink; one ``{sink, ok, error, finished_at}`` per sink."""
    results = []
    for sink in settings.sinks:
        error = None
        try:
            if sink == "command":
                _run_command(settings, body)
            else:
                _post(settings.webhook, json.dumps(body).encode(), settings.timeout_sec)
        except Exception as exc:
            error = _bounded(exc, settings) or type(exc).__name__
            logger.warning("notify: %s sink failed for %s: %s", sink, body.get("event"), error)
        results.append({"sink": sink, "ok": error is None, "error": error,
                        "finished_at": _now()})
    return results


def _run_command(settings: Settings, body: dict) -> None:
    env = {**os.environ, "GARUDA_NOTIFY_EVENT": str(body.get("event")),
           "GARUDA_NOTIFY_FLOW": str(body.get("flow_id") or "")}
    try:
        completed = subprocess.run(list(settings.command), input=json.dumps(body).encode(),
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=settings.timeout_sec, env=env,
                                   start_new_session=True, check=False)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"command timed out after {settings.timeout_sec:g}s") from None
    if completed.returncode != 0:
        raise RuntimeError(f"command exited {completed.returncode}")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: ARG002 - fixed signature
        return None


def _post(url: str, body: bytes, timeout: float) -> None:
    """POST the JSON payload; redirects are refused so the payload goes nowhere else."""
    request = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "User-Agent": "garuda-notify"})
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=timeout) as response:
        if not 200 <= response.status < 300:
            raise RuntimeError(f"webhook answered HTTP {response.status}")


def _deliver_and_record(settings: Settings, body: dict, path: Path) -> None:
    try:
        results = deliver(settings, body)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["deliveries"] = results
        temporary = path.with_name(path.name + ".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(record, handle, sort_keys=True)
        os.replace(temporary, path)
    except Exception as exc:
        logger.warning("notify: could not record delivery: %s", _bounded(exc, settings))
    finally:
        with _threads_lock:
            _threads.discard(threading.current_thread())


def drain(timeout: float | None = None) -> None:
    """Wait for outstanding deliveries (tests and ``garuda notify test``)."""
    with _threads_lock:
        pending = list(_threads)
    for thread in pending:
        thread.join(timeout)


def notify_flow_state(store, flow_session: str, updates: dict) -> None:
    """The engine's hook: notify a published terminal or waiting flow state. Never raises."""
    try:
        state = updates.get("flow_state")
        if state not in {"completed", "stopped", "quarantined", "interrupted"}:
            return
        settings = load_settings()
        if settings is None:
            return
        stop = updates.get("flow_stop") if isinstance(updates.get("flow_stop"), dict) else {}
        mapped = event_for(state, stop.get("code"))
        if mapped is None:
            return
        event, code = mapped
        step = stop.get("step") if isinstance(stop.get("step"), str) else None
        emit(store, flow_session, event, step=step,
             attempt=latest_attempt(store, flow_session, step), stop_code=code,
             flow_state=state, settings=settings)
    except Exception:
        pass
