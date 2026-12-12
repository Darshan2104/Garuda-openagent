"""Shared workspace-path resolution with lexical confinement.

Confinement is enforced on the **logical** (lexically-normalized) path — `..`
segments and absolute paths that climb outside the workspace root are rejected —
but symlinks are NOT resolved away first. This gives the file tools the same
reach as `bash` on any path the model can name: an in-workspace symlink such as
`corpus/ -> /data/corpus` is followed by both `read_file` and `bash`, while
`../etc/passwd` and `/etc/passwd` stay blocked. (Physical isolation of symlink
targets is the OS sandbox's job, not the resolver's.)

One exception to "lexical only" (#1156): an absolute path that is lexically
outside the root but reaches it through a symlinked ancestor (macOS `/tmp ->
/private/tmp`, `/var -> /private/var`) is re-anchored onto the root. Only the
shortest prefix whose real path is the root or inside it is resolved; the rest
of the path stays lexical, so the result is one the model could already name
relatively. Paths that resolve outside the root stay refused. A guardrail, not
a sandbox boundary.
"""

import os
from pathlib import Path

from garuda.workspace.protocol import WorkspaceAccessDenied


class WorkspaceUnavailable(OSError):
    """The workspace is not an existing directory (#774, #798).

    ``code`` matches the CLI refusal: ``workspace.missing`` or
    ``workspace.not_directory``. The concrete subclasses are also a
    ``FileNotFoundError`` or ``NotADirectoryError``.
    """

    code = "workspace.unavailable"


class WorkspaceMissing(WorkspaceUnavailable, FileNotFoundError):
    code = "workspace.missing"


class WorkspaceNotDirectory(WorkspaceUnavailable, NotADirectoryError):
    code = "workspace.not_directory"


def workspace_refusal(workspace) -> str | None:
    """A typed refusal for a workspace that is not an existing directory,
    checked before any config, session or lease touches it (#774)."""
    path = Path(workspace).expanduser()
    if not path.exists():
        return f"{WorkspaceMissing.code}: {workspace} does not exist"
    if not path.is_dir():
        return f"{WorkspaceNotDirectory.code}: {workspace} is not a directory"
    return None


def require_workspace(workspace) -> None:
    """Raise the typed :class:`WorkspaceUnavailable` for :func:`workspace_refusal`."""
    path = Path(workspace).expanduser()
    if not path.exists():
        raise WorkspaceMissing(f"{workspace} does not exist")
    if not path.is_dir():
        raise WorkspaceNotDirectory(f"{workspace} is not a directory")


def resolve_workspace_path(workspace_root: Path, path: str, confine: bool) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        full = Path(os.path.normpath(str(candidate)))
    else:
        full = Path(os.path.normpath(str(workspace_root / candidate)))
    if confine and full != workspace_root and not full.is_relative_to(workspace_root):
        anchored = _reanchor(workspace_root, full) if candidate.is_absolute() else None
        if anchored is not None:
            return anchored
        raise WorkspaceAccessDenied(
            f"Path {path} is outside the workspace root {workspace_root}. "
            "Pass an explicit workspace or disable confinement."
        )
    return full


def _reanchor(workspace_root: Path, full: Path) -> Path | None:
    """Map an absolute ``full`` spelled through a symlinked ancestor onto the
    root, or ``None`` when no prefix of it really is the root or inside it."""
    for prefix in (*reversed(full.parents), full):
        try:
            real = Path(os.path.realpath(prefix))
        except (OSError, ValueError):
            return None
        if real == workspace_root or real.is_relative_to(workspace_root):
            return real / full.relative_to(prefix)
    return None


def workspace_relative(workspace_root: str, path: str) -> str | None:
    """``path`` as a posix workspace-relative path, or ``None`` if it is outside.

    For reporting (the changed-files list, the context pack), not for access
    control: a relative path is normalised and kept unless ``..`` climbs out;
    an absolute path is made relative when it sits under the root, lexically or
    through a symlinked alias of the root (macOS ``/tmp`` -> ``/private/tmp``).
    Never raises.
    """
    try:
        if not path or not workspace_root:
            return None
        if not os.path.isabs(path):
            rel = os.path.normpath(path)
            if rel == "." or rel == ".." or rel.startswith("../"):
                return None
            return Path(rel).as_posix()
        root = os.path.normpath(workspace_root)
        full = os.path.normpath(path)
        if Path(full).is_relative_to(root) and full != root:
            return Path(os.path.relpath(full, root)).as_posix()
        real_root = os.path.realpath(root)
        real_full = os.path.realpath(full)
        if Path(real_full).is_relative_to(real_root) and real_full != real_root:
            return Path(os.path.relpath(real_full, real_root)).as_posix()
    except (OSError, ValueError):
        return None
    return None


def read_path_bytes(path: Path, max_bytes: int | None = None) -> bytes:
    if max_bytes is None:
        return path.read_bytes()
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError("max_bytes must be a nonnegative integer")
    with path.open("rb") as handle:
        content = handle.read(max_bytes + 1)
    return check_read_size(content, max_bytes)


def check_read_size(content: bytes, max_bytes: int | None) -> bytes:
    if max_bytes is not None and len(content) > max_bytes:
        raise ValueError(f"File exceeds {max_bytes} byte limit")
    return content
