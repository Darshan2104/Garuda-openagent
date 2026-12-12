"""#1156: an absolute path that reaches the workspace through a symlinked
ancestor (macOS ``/tmp -> /private/tmp``, ``/var -> /private/var``) is accepted.

Simulated on Linux: ``<tmp>/tmp`` is a symlink to ``<tmp>/private``, and the
workspace is ``<tmp>/tmp/ws``, so its resolved root is ``<tmp>/private/ws`` while
the model spells paths the way the user's cwd does. Outside paths stay refused.
"""

from pathlib import Path

import pytest

from garuda.workspace import paths
from garuda.workspace.local import LocalEnvironment
from garuda.workspace.paths import resolve_workspace_path
from garuda.workspace.protocol import WorkspaceAccessDenied
from tests.planted_bugs import Fault, assert_catches


def _alias_layout(base: Path) -> tuple[Path, Path]:
    """Return (alias spelling of the workspace, resolved workspace root)."""
    (base / "private" / "ws").mkdir(parents=True)
    (base / "private" / "other").mkdir()
    (base / "tmp").symlink_to(base / "private")
    return base / "tmp" / "ws", (base / "private" / "ws").resolve()


async def _write_through_alias(base: Path) -> None:
    alias_ws, root = _alias_layout(base)
    env = LocalEnvironment(workspace_root=alias_ws)
    try:
        await env.write_file(str(alias_ws / "note.txt"), "hello\n")
    except WorkspaceAccessDenied as exc:
        raise AssertionError(f"alias path refused: {exc}") from exc
    assert (root / "note.txt").read_text() == "hello\n"
    assert await env.read_file(str(alias_ws / "note.txt")) == "hello\n"


def _outside_stays_refused(base: Path) -> None:
    alias_ws, root = _alias_layout(base)
    (base / "outside").mkdir()
    (base / "escape").symlink_to(base / "outside")
    for spelled in (
        str(base / "tmp" / "other" / "x"),  # sibling of ws through the alias
        str(alias_ws / ".." / "other" / "x"),
        str(base / "tmp"),  # the alias of the root's parent
        str(base / "escape" / "x"),  # outside link to an outside dir
        "/etc/passwd",
    ):
        try:
            got = resolve_workspace_path(root, spelled, True)
        except WorkspaceAccessDenied:
            continue
        raise AssertionError(f"outside path accepted: {spelled} -> {got}")


def test_write_and_read_through_symlinked_ancestor(tmp_path: Path):
    def _no_reanchor(mp: pytest.MonkeyPatch) -> None:
        mp.setattr(paths, "_reanchor", lambda root, full: None)

    assert_catches(_write_through_alias,
                   Fault("reanchor-disabled", _no_reanchor, r"alias path refused"), tmp_path)


def test_outside_paths_still_refused_through_alias(tmp_path: Path):
    def _reanchor_any_prefix(mp: pytest.MonkeyPatch) -> None:
        # The containment test skipped: any existing prefix is re-anchored.
        mp.setattr(paths, "_reanchor",
                   lambda root, full: Path(paths.os.path.realpath(full)))

    assert_catches(_outside_stays_refused,
                   Fault("reanchor-skips-containment", _reanchor_any_prefix,
                         r"outside path accepted"), tmp_path)


def test_alias_is_reanchored_onto_the_root(tmp_path: Path):
    alias_ws, root = _alias_layout(tmp_path)
    assert resolve_workspace_path(root, str(alias_ws), True) == root
    # A leaf that does not exist yet (the write case) is accepted.
    assert resolve_workspace_path(root, str(alias_ws / "sub" / "f.txt"), True) == root / "sub" / "f.txt"
    # Unconfined and relative spellings are unchanged.
    assert resolve_workspace_path(root, str(alias_ws / "a"), False) == alias_ws / "a"
    assert resolve_workspace_path(root, "sub/f.txt", True) == root / "sub" / "f.txt"


def test_in_workspace_symlink_stays_lexical_after_reanchor(tmp_path: Path):
    alias_ws, root = _alias_layout(tmp_path)
    (tmp_path / "corpus").mkdir()
    (root / "link").symlink_to(tmp_path / "corpus")
    # Same result as the relative spelling `link/x`: the link is not resolved.
    assert resolve_workspace_path(root, str(alias_ws / "link" / "x"), True) == root / "link" / "x"
    assert resolve_workspace_path(root, "link/x", True) == root / "link" / "x"


def test_outside_link_to_a_workspace_directory_is_accepted(tmp_path: Path):
    _, root = _alias_layout(tmp_path)
    (root / "sub").mkdir()
    (tmp_path / "shortcut").symlink_to(root / "sub")
    assert resolve_workspace_path(root, str(tmp_path / "shortcut" / "f"), True) == root / "sub" / "f"
