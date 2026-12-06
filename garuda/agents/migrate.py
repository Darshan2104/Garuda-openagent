"""``garuda agent migrate PATH [--write]`` (plan task H.1, #159).

Previews a legacy profile as a version 1 definition and the semantic
difference between the two (it should be none). ``--write`` replaces the file
atomically, keeping a timestamped backup, and refuses if the file changed
since it was read (no clobber). In ``agent.md`` the body is kept as it was.
Where version 1 is stricter — an unknown tool it now refuses, say — the
difference is shown as safety tightening and ``--write`` needs
``--accept-tightening``. A version 1 file is left alone, so repeating
``--write`` changes nothing.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import hashlib
import os
import stat
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from garuda.agents import resolve, spec


@dataclass
class Migration:
    path: Path
    text: str | None  # None: already version 1
    digest: str
    diff: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    tightening: list[str] = field(default_factory=list)
    refused: str | None = None  # the refusal the file meets where it is (either form)


def _profile_dict(profile) -> dict:
    data = dataclasses.asdict(profile)
    for key in ("source_path", "spec_version"):
        data.pop(key, None)
    data["declared_fields"] = sorted(data["declared_fields"])
    return data


def _resolve_bytes(path: Path, data: bytes, authority: str = resolve.INLINE):
    source = resolve.Source(authority, path, hashlib.sha256(data).hexdigest(),
                            f"project/{path.stem}", path.parent)
    return resolve.resolve_source(source, data, [])


def plan(path: str | Path, workspace: str | Path = ".") -> Migration:
    """The version 1 form of ``path``. The comparison is between the two forms
    alone; a file inside ``workspace`` is also activated as project content, so
    a refusal it meets there (``agent.required_gate``) is reported in
    :attr:`Migration.refused`, since migrating would not lift it."""
    target = Path(path)
    data = resolve._read(target, target.parent)
    digest = hashlib.sha256(data).hexdigest()
    source = resolve.Source(resolve.INLINE, target, digest, f"project/{target.stem}",
                            target.parent)
    doc, warnings, _declared, is_v1 = resolve.parse_source(source, data)
    if is_v1:
        return Migration(target, None, digest)
    # A legacy profile never loaded user memory; its version 1 form says so
    # rather than opting in to the new default (H.4).
    doc.setdefault("memory", {}).setdefault("user", False)
    # Likewise it could start any subagent; version 1 defaults to read-only ones (H.6).
    if isinstance(doc.get("tools"), dict):
        doc["tools"].setdefault("subagents", None)
    else:
        doc["tools"] = {"subagents": None}
    body = None
    if target.suffix == ".md":
        instructions = dict(doc.get("instructions") or {})
        body = instructions.pop("text", None)
        if instructions:
            doc["instructions"] = instructions
        else:
            doc.pop("instructions", None)
    rendered = yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, allow_unicode=True)
    text = f"---\n{rendered}---\n\n{body}\n" if target.suffix == ".md" else rendered
    if target.suffix == ".md" and body is None:
        text = f"---\n{rendered}---\n"
    migration = Migration(target, text, digest, dropped=warnings)
    before = _profile_dict(resolve.activate(_resolve_bytes(target, data)))
    try:
        after = _profile_dict(resolve.activate(_resolve_bytes(target, text.encode())))
    except spec.AgentSpecError as exc:
        migration.tightening.append(str(exc))
        return migration
    for key in sorted(set(before) | set(after)):
        if before.get(key) != after.get(key):
            migration.diff.append(f"~ {key}: {before.get(key)!r} -> {after.get(key)!r}")
    authority = resolve.path_authority(target, workspace)
    if authority != resolve.INLINE:
        for form in (data, text.encode()):
            try:
                resolve.activate(_resolve_bytes(target, form, authority))
            except spec.AgentSpecError as exc:
                migration.refused = str(exc)
                break
    return migration


def write(migration: Migration) -> Path:
    """Replace the file with its version 1 form; returns the backup path."""
    with migration.path.open("rb") as source:
        data = source.read()
        mode = stat.S_IMODE(os.fstat(source.fileno()).st_mode)
    current = hashlib.sha256(data).hexdigest()
    if current != migration.digest:
        raise spec.AgentSpecError("agent.migrate_conflict", "",
                                  f"{migration.path} changed since it was read; run again")
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup = migration.path.with_name(f"{migration.path.name}.bak-{stamp}")
    fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
    finally:
        os.close(fd)
    fd, name = tempfile.mkstemp(prefix=f".{migration.path.name}.", suffix=".tmp",
                                dir=migration.path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(migration.text)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
        os.replace(tmp, migration.path)
    finally:
        tmp.unlink(missing_ok=True)
    return backup
