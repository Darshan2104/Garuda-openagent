"""An in-place edit never rewrites bytes it could not decode (#990 review)."""

from __future__ import annotations

import pytest

from garuda.tools.edit import EditTool
from garuda.tools.multi_edit import MultiEditTool
from garuda.tools.protocol import ToolContext


class _LossyEnv:
    """A backend whose read_file decodes with errors="replace", as docker does."""

    def __init__(self, data: bytes):
        self.data = data
        self.writes: list[str] = []

    async def read_file(self, path: str) -> str:
        return self.data.decode("utf-8", errors="replace")

    async def read_bytes(self, path: str, *, max_bytes: int | None = None) -> bytes:
        return self.data

    async def write_file(self, path: str, content: str) -> None:
        self.writes.append(content)


def _ctx() -> ToolContext:
    return ToolContext(session_id="s")


@pytest.mark.parametrize("tool,args", [
    (EditTool(), {"old_string": "name", "new_string": "nom"}),
    (MultiEditTool(), {"edits": [{"old_string": "name", "new_string": "nom"}]}),
])
async def test_a_non_utf8_file_is_refused_not_rewritten(tool, args):
    env = _LossyEnv("name = 'caf\xe9'\n".encode("latin-1"))
    result = await tool.execute({"path": "a.py", **args}, env, _ctx())
    assert result.is_error and "not valid UTF-8" in result.content
    assert env.writes == []


async def test_a_real_replacement_character_still_edits():
    env = _LossyEnv("name = '�'\n".encode())
    result = await EditTool().execute(
        {"path": "a.py", "old_string": "name", "new_string": "nom"}, env, _ctx())
    assert not result.is_error, result.content
    assert env.writes == ["nom = '�'\n"]


async def test_a_local_non_utf8_file_is_refused(tmp_path):
    from garuda.workspace.local import LocalEnvironment

    (tmp_path / "a.py").write_bytes("name = 'caf\xe9'\n".encode("latin-1"))
    env = LocalEnvironment(str(tmp_path))
    result = await EditTool().execute(
        {"path": "a.py", "old_string": "name", "new_string": "nom"}, env, _ctx())
    assert result.is_error and "not valid UTF-8" in result.content
    assert (tmp_path / "a.py").read_bytes() == "name = 'caf\xe9'\n".encode("latin-1")
