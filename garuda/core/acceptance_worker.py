"""Fixed acceptance probe/publication operations, invoked only by an owned worker."""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import stat
import sys
import time
from pathlib import Path

from garuda.config_sources import open_source_folder
from garuda.core.acceptance_records import CheckRecords
from garuda.runtime.private_records import FLAGS, open_directory, private_file, read_record


class AuthorityChanged(Exception):
    pass


class OwnershipChanged(Exception):
    pass


class WorkspaceChanged(Exception):
    pass


class CheckUncertain(Exception):
    pass


def _owner(data):
    from garuda.runtime.recovery import _process_identity

    snapshot = data["snapshot"]
    if not isinstance(snapshot, dict) or set(snapshot) != {"root", "lease"}:
        raise ValueError("invalid retained ownership snapshot")
    lease = snapshot["lease"]
    keys = {"workspace", "session_id", "mode", "pid", "identity", "pgid", "epoch"}
    if not isinstance(lease, dict) or set(lease) != keys or lease["mode"] != "mutating":
        raise ValueError("invalid mutating ownership binding")
    if os.path.realpath(lease["workspace"]) != lease["workspace"]:
        raise ValueError("workspace binding changed")
    directory = open_directory(Path(snapshot["root"]))
    lock = None
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError("lease directory is not private")
        lock = os.open(".lock", os.O_RDWR | FLAGS, dir_fd=directory)
        private_file(lock)
        deadline = time.monotonic() + 5
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ValueError("lease read lock is unavailable") from None
                time.sleep(0.01)
        name = hashlib.sha256(lease["workspace"].encode()).hexdigest()[:32] + ".json"
        record = read_record(directory, name, versions=(2,))
        if record is None or set(record) != {"version", "holders"} or not isinstance(record["holders"], list):
            raise ValueError("durable lease record is unavailable")
        holders = [holder for holder in record["holders"] if holder.get("session_id") == lease["session_id"]]
        if (len(holders) != 1 or any(holders[0].get(key) != lease[key] for key in keys)
                or _process_identity(lease["pid"]) != lease["identity"]):
            raise ValueError("retained issuer no longer matches durable ownership")
        holder = holders[0]
        if (len(record["holders"]) != 1
                or any(type(holder.get(key)) not in (int, float) or not math.isfinite(holder[key])
                       for key in ("acquired_at", "heartbeat_at", "ttl_sec"))
                or holder["ttl_sec"] <= 0):
            raise ValueError("durable mutating lease has invalid liveness evidence")
        if time.time() - holder["heartbeat_at"] > holder["ttl_sec"]:
            raise ValueError("parent heartbeat expired")
        return {"valid": True}
    finally:
        if lock is not None:
            os.close(lock)
        os.close(directory)


def _sources(data):
    sources = data["sources"]
    if not isinstance(sources, list) or len(sources) > 32:
        raise ValueError("invalid frozen source list")
    for source in sources:
        if not isinstance(source, dict) or set(source) != {"path", "digest"}:
            raise ValueError("invalid frozen source")
        path = Path(source["path"])
        try:
            # Garuda's packaged files are exempt from the private-ancestor rule
            # (#1230); configuration sources are not.
            parent = open_source_folder(path)
        except FileNotFoundError:
            if source["digest"] is None:
                continue
            raise AuthorityChanged("frozen check source parent disappeared") from None
        fd = None
        try:
            try:
                fd = os.open(path.name, os.O_RDONLY | FLAGS, dir_fd=parent)
            except FileNotFoundError:
                if source["digest"] is None:
                    continue
                raise AuthorityChanged("frozen check source disappeared") from None
            if source["digest"] is None:
                raise AuthorityChanged("absent check source appeared")
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("source is not a regular file")
            with os.fdopen(os.dup(fd), "rb") as handle:
                raw = handle.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != source["digest"]:
                raise ValueError("frozen source differs")
        finally:
            if fd is not None:
                os.close(fd)
            os.close(parent)
    return {"valid": True}


def _sanitize_git_environment():
    # This process is disposable and has no unrelated runtime work. Preserve the
    # existing fingerprint algorithm while disabling repository Git helpers and
    # inherited redirection/index state for these owned read-only probes.
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            del os.environ[key]
    config = {"core.fsmonitor": "false", "core.hooksPath": os.devnull,
              "core.untrackedCache": "false"}
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_CONFIG_COUNT=str(len(config)), GIT_TERMINAL_PROMPT="0")
    for index, (key, value) in enumerate(config.items()):
        os.environ[f"GIT_CONFIG_KEY_{index}"] = key
        os.environ[f"GIT_CONFIG_VALUE_{index}"] = value


def _fingerprint(data):
    _sanitize_git_environment()
    from garuda.core.acceptance import fingerprint

    value = fingerprint(data["workspace"])
    if value is None:
        raise ValueError("candidate fingerprint is unavailable")
    return {"fingerprint": value}


def _context(data):
    try:
        _owner({"snapshot": data["snapshot"]})
    except Exception as exc:
        raise OwnershipChanged from exc
    workspace = data["workspace"]
    if data["snapshot"]["lease"]["workspace"] != workspace or os.path.realpath(workspace) != workspace:
        raise WorkspaceChanged("workspace scope changed")
    info = os.stat(workspace, follow_symlinks=False)
    if (not stat.S_ISDIR(info.st_mode) or [info.st_dev, info.st_ino] != data["workspace_identity"]):
        raise WorkspaceChanged("workspace directory identity changed")
    cwd = os.path.realpath(os.path.join(workspace, data["cwd"]))
    if cwd != workspace and Path(workspace) not in Path(cwd).parents:
        raise WorkspaceChanged("check cwd leaves workspace")
    if not os.path.isdir(cwd):
        raise ValueError("check cwd is unavailable")
    try:
        _sources({"sources": data["sources"]})
    except Exception as exc:
        raise AuthorityChanged from exc
    return {**_fingerprint({"workspace": workspace}), "cwd": cwd}


def _may_supersede(records, expected, owner):
    """Refuse a check-phase rerun unless the interrupted phase can have no writer (#772).

    Its owner must be another, provably dead process, and every check it
    recorded must be terminal, never launched or absent: a launch-authorized
    or active check without its terminal receipt may still be running.
    """
    from garuda.runtime.ownership import owner_liveness

    current, reference = records.current_phase()
    previous = current["owner"]
    if (reference["digest"] != expected or previous == owner
            or owner_liveness({key: previous[key] for key in ("pid", "identity", "pgid")})
            is not False):
        raise OwnershipChanged("the interrupted check phase owner is not proved gone")
    if records.reconcile_unfinished()["classification"] == "uncertain":
        raise CheckUncertain("a check of the interrupted phase never settled")


def dispatch(operation, data):
    if not isinstance(data, dict):
        raise ValueError("operation input is not a mapping")
    schemas = {"admitted-sources": {"sources"}, "fingerprint": {"workspace"}, "sources": {"sources"}, "owner": {"snapshot"},
               "context": {"snapshot", "workspace", "workspace_identity", "cwd", "sources"},
               "prepare": {"session_dir", "binding", "summary", "limits"},
               "transition": {"session_dir", "binding", "expected", "phase", "fields"},
               "terminal": {"session_dir", "binding", "receipt"},
               "reconcile": {"session_dir", "binding"},
               "flow-evidence-begin": {"snapshot", "session_dir", "parent_id", "workspace"},
               "flow-evidence-resume": {"snapshot", "session_dir", "parent_id", "workspace",
                                        "candidate", "coverage", "baseline_digest"},
               "flow-evidence-version": {"snapshot", "session_dir", "parent_id", "workspace"},
               "flow-evidence-boundary": {"snapshot", "session_dir", "parent_id", "workspace",
                                          "ordinal", "step", "attempt"},
               "flow-evidence-finalize": {"snapshot", "session_dir", "parent_id", "workspace",
                                          "coverage"},
               "flow-verification-prepare": {"snapshot", "session_dir", "parent_id",
                                             "phase", "sources"},
               "flow-verification-commit": {"snapshot", "session_dir", "parent_id",
                                            "phase", "phase_digest", "sources",
                                            "results", "references", "verdict"}}
    fields = set(data)
    if operation in {"flow-evidence-version", "flow-evidence-boundary", "flow-evidence-finalize",
                     "flow-verification-prepare", "flow-verification-commit"}:
        fields.discard("baseline_digest")
    if operation == "flow-verification-prepare":
        fields.discard("supersedes")
    if operation not in schemas or fields != schemas[operation]:
        raise ValueError("unsupported operation or fields")
    if operation == "admitted-sources":
        from garuda.config_sources import verify_sources

        return verify_sources(data["sources"])
    if operation == "fingerprint":
        return _fingerprint(data)
    if operation == "sources":
        return _sources(data)
    if operation == "owner":
        return _owner(data)
    if operation == "context":
        return _context(data)
    if operation.startswith("flow-evidence-"):
        from garuda.workspace.flow_evidence import FlowEvidenceStore

        _owner({"snapshot": data["snapshot"]})
        _sanitize_git_environment()
        store = FlowEvidenceStore(data["session_dir"], data["parent_id"],
                                  data["workspace"], data["snapshot"],
                                  baseline_digest=data.get("baseline_digest"))
        if operation == "flow-evidence-begin":
            return store.begin()
        if operation == "flow-evidence-version":
            return store.version()
        if operation == "flow-evidence-resume":
            return store.resume(data["candidate"], data["coverage"])
        if operation == "flow-evidence-boundary":
            return store.boundary(data["ordinal"], data["step"], data["attempt"])
        return store.finalize(data["coverage"])
    if operation.startswith("flow-verification-"):
        from garuda.flows.verification_records import FlowVerificationRecords
        from garuda.workspace.flow_evidence import FlowEvidenceStore

        phase = data["phase"]
        records = FlowVerificationRecords(data["session_dir"], data["parent_id"])
        records.validate_phase(phase)
        snapshot = data["snapshot"]
        lease = snapshot["lease"]
        if (phase["parent_id"] != data["parent_id"]
                or phase["workspace"] != lease["workspace"]
                or phase["owner"] != {key: lease[key]
                                       for key in ("pid", "identity", "pgid", "epoch")}):
            raise OwnershipChanged("verification phase belongs to another owner")
        invalidation = data.get("verdict") if operation == "flow-verification-commit" else None
        try:
            current = _context({"snapshot": snapshot, "workspace": phase["workspace"],
                                "workspace_identity": phase["workspace_identity"],
                                "cwd": ".", "sources": data["sources"]})
        except AuthorityChanged:
            if invalidation != {"status": "invalidated", "code": "verification.authority_changed"}:
                raise
            current = _fingerprint({"workspace": phase["workspace"]})
        if current["fingerprint"] != phase["candidate"] and invalidation not in (
                {"status": "invalidated", "code": "verification.candidate_changed"},
                {"status": "invalidated", "code": "verification.check_changed_tree"},
                {"status": "invalidated", "code": "verification.authority_changed"}):
            raise WorkspaceChanged("flow verification candidate changed")
        FlowEvidenceStore(data["session_dir"], data["parent_id"],
                          phase["workspace"], snapshot,
                          baseline_digest=data.get("baseline_digest")).manifest(phase["evidence_digest"])
        if operation == "flow-verification-prepare":
            supersedes = data.get("supersedes")
            if supersedes is not None:
                _may_supersede(records, supersedes, phase["owner"])
            return records.prepare(phase, supersedes=supersedes)
        return records.commit(data["phase_digest"], data["results"],
                              data["references"], data["verdict"])
    store = CheckRecords(data["session_dir"], data["binding"])
    if operation == "prepare":
        return store.prepare(data["summary"], data["limits"])
    if operation == "transition":
        return store.transition(data["expected"], data["phase"], **data["fields"])
    if operation == "terminal":
        return store.terminal(data["receipt"])
    return store.reconcile(full_result=True)


def main():
    try:
        fd = int(os.environ.pop("GARUDA_OWNED_INPUT_FD"))
        with os.fdopen(fd, "rb") as handle:
            raw = handle.read(65_537)
        if len(raw) > 65_536:
            raise ValueError("owned input exceeds its bound")
        request = json.loads(raw)
        if not isinstance(request, dict) or set(request) != {"operation", "data"}:
            raise ValueError("invalid owned operation envelope")
        value = dispatch(request["operation"], request["data"])
        response = {"ok": True, "value": value}
    except Exception as exc:
        # Source paths, commands, raw environment, and incidental exception
        # text are not an operation's diagnostic channel.
        response = {"ok": False, "value": type(exc).__name__}
    raw = json.dumps(response, sort_keys=True)
    if len(raw) > 3000:
        raw = json.dumps({"ok": False, "value": "OperationResultTooLarge"})
    sys.stdout.write(raw)


if __name__ == "__main__":
    main()
