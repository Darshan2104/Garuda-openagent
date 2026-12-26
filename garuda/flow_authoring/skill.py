"""The shipped ``garuda-flows`` skill: its text, and installing it for an agent."""

from __future__ import annotations

import os
from pathlib import Path

NAME = "garuda-flows"
SOURCE = Path(__file__).parent / NAME / "SKILL.md"


class SkillRefused(Exception):
    pass


def text() -> str:
    return SOURCE.read_text(encoding="utf-8")


def body() -> str:
    """The skill without its front matter: what a model is given."""
    return text().split("\n---\n", 1)[1].strip()


def install_dir(target: str) -> Path:
    """The skills folder of ``garuda``, ``claude`` or ``codex`` for this user."""
    if target == "garuda":
        from garuda.skills.sources import user_skills_dir

        return user_skills_dir()
    # Codex reads a user's own skills from ~/.agents/skills, not from its state folder.
    return Path.home() / {"claude": ".claude", "codex": ".agents"}[target] / "skills"


def install(folder: Path) -> tuple[Path, bool]:
    """Write ``folder/garuda-flows/SKILL.md``: ``(path, written)``. An existing file is never
    replaced: the same text is left as it is, any other refuses (:class:`SkillRefused`)."""
    path = folder / NAME / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # O_EXCL: neither a file made meanwhile nor a link is ever written through.
        handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        try:
            same = path.read_bytes() == SOURCE.read_bytes()
        except OSError:
            same = False
        if same:
            return path, False
        raise SkillRefused(
            f"{path} is already there and differs from the skill this Garuda ships (you changed "
            "it, or it is from another version). It was left as it is. To take the shipped one, "
            "move your file away and run this again") from None
    with os.fdopen(handle, "wb") as out:
        out.write(SOURCE.read_bytes())
    return path, True
