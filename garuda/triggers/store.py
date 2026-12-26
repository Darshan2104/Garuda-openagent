"""One owner-only document per trigger: ``<root>/triggers/<name>/state.json``.

Everything about a trigger is in one file, replaced atomically under that
trigger's own cross-process lock (:mod:`garuda.runtime.strict_store`). So an
event's claim, the source's cursor and the failure count change together or not
at all, and no crash leaves two files that disagree.

A document that cannot be read or does not have this shape raises
``CorruptRecord``. It may hold a claim, so its trigger starts nothing until a
person looks; the other triggers go on.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path

from garuda.runtime import strict_store as ss
from garuda.triggers.settings import valid_name

#: ``queued``: claimed, nothing started. ``starting``: a flow process was, or was
#: about to be, launched and has not taken the event. ``running``: it has.
ACTIVE = ("queued", "starting", "running")
#: ``waiting``: the flow stopped for a person or a usage limit.
ENDED = ("completed", "waiting", "stopped", "start_failed", "uncertain")
SKIPPED = "skipped"
STATES = (*ACTIVE, *ENDED, SKIPPED)
#: History kept per trigger: ended runs, and as many skipped events.
KEEP = 100
#: Ids of events no longer in the history that are still never started again.
KEEP_SEEN = 4096

_EMPTY = {
    "version": 1, "on_digest": None, "source_state": None, "note": None, "absent_since": None,
    "paused": None, "failures": 0, "events": [], "started_ids": [], "other_ids": [], "starts": [],
    "notices": [],
}
_TYPES = {
    "on_digest": (str, type(None)), "source_state": (dict, type(None)), "note": (str, type(None)),
    "absent_since": (int, float, type(None)), "paused": (dict, type(None)), "failures": int,
    "events": list, "started_ids": list, "other_ids": list, "starts": list, "notices": list,
}


def default_root() -> Path:
    override = os.environ.get("GARUDA_TRIGGERS_ROOT")
    if override:
        return Path(override).expanduser().absolute()
    from garuda.config.agent_home import global_settings_path

    return (global_settings_path().parent / "triggers").absolute()


def event_id(trigger: str, key: str) -> str:
    return hashlib.sha256(f"{trigger}\0{key}".encode()).hexdigest()[:16]


def _checked(path: Path, document: dict) -> dict:
    ok = all(isinstance(document.get(name), kinds) for name, kinds in _TYPES.items())
    ok = ok and all(isinstance(row, dict) and isinstance(row.get("id"), str)
                    and isinstance(row.get("key"), str) and row.get("state") in STATES
                    for row in document["events"])
    ok = ok and all(isinstance(n, dict) for n in document["notices"])
    ok = ok and all(isinstance(at, (int, float)) for at in document["starts"])
    if not ok:
        raise ss.CorruptRecord(f"trigger record {path} is not one Garuda wrote; refusing")
    return document


class TriggerStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root is not None else default_root()

    def directory(self, name: str) -> Path:
        if not valid_name(name):
            raise ValueError(f"{name!r} is not a trigger name")
        return self.root / "triggers" / name

    def log_path(self, name: str, event: str) -> Path:
        return self.directory(name) / f"{event}.log"

    def names(self) -> list[str]:
        """Every trigger with a record, in the settings or not."""
        try:
            return sorted(p.name for p in (self.root / "triggers").iterdir()
                          if valid_name(p.name) and p.is_dir())
        except FileNotFoundError:
            return []

    def read(self, name: str) -> dict:
        """The document as last written; a fresh one when there is none."""
        path = self.directory(name) / "state.json"
        found = ss.read_document(path, versions=(1,))
        return _checked(path, found) if found is not None else json.loads(json.dumps(_EMPTY))

    @contextlib.contextmanager
    def edit(self, name: str) -> Iterator[dict]:
        """The document under its lock, saved on a clean exit when it changed.

        An exception, a full disk included, leaves the old document. Never wait for
        anything outside this computer, or start a flow, inside this block.
        """
        directory = self.directory(name)
        with ss.exclusive_lock(directory) as directory_fd:
            document = self.read(name)
            before = json.dumps(document, sort_keys=True)
            yield document
            dropped = _trim(document)
            if json.dumps(document, sort_keys=True) == before:
                return
            _clear_leftovers(directory)
            ss.write_locked_document(directory_fd, directory / "state.json", document)
        for row in dropped:
            with contextlib.suppress(OSError):
                self.log_path(name, row["id"]).unlink(missing_ok=True)


def _clear_leftovers(directory: Path) -> None:
    """Under the lock ours is the only writer: a temporary file is from a failed write."""
    for leftover in directory.glob(".state.json.*.tmp"):
        leftover.unlink(missing_ok=True)


def _trim(document: dict) -> list[dict]:
    """Drop the oldest finished events past the limits; their ids stay known."""
    rows, dropped = document["events"], []
    for kept in (ENDED, (SKIPPED,)):
        dropped += [row for row in rows if row["state"] in kept][:-KEEP]
    if dropped:
        gone = {row["id"] for row in dropped}
        document["events"] = [row for row in rows if row["id"] not in gone]
    for name in ("started_ids", "other_ids"):
        document[name] = document[name][-KEEP_SEEN:]
    return dropped


def find(document: dict, event: str) -> dict | None:
    return next((row for row in document["events"] if row["id"] == event), None)


def known(document: dict, event: str) -> bool:
    return (find(document, event) is not None or event in document["started_ids"]
            or event in document["other_ids"])


def active(document: dict, *states: str) -> list[dict]:
    return [row for row in document["events"] if row["state"] in (states or ACTIVE)]
