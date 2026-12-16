"""MCP tools/call results: images reach the model as images, never as base64 text (#1201)."""

import base64
from pathlib import Path

from mcp import types

import garuda.mcp.client as mcp_client
from garuda.core.loop import DefaultAgent
from garuda.mcp.client import McpRemoteTool
from garuda.mcp.content import MCP_MAX_IMAGES, MCP_RESOURCE_TEXT_CHARS, tool_call_result
from garuda.model.litellm_model import _message_to_litellm
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools, image_read
from garuda.types import AgentConfig, Role, ToolCall
from garuda.workspace.local import LocalEnvironment
from tests.planted_bugs import Fault, assert_catches

_PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 3000).decode("ascii")
_JPEG = base64.b64encode(b"\xff\xd8\xff" + b"\x01" * 2000).decode("ascii")


def _image(data: str = _PNG, mime: str = "image/png") -> types.ImageContent:
    return types.ImageContent(type="image", data=data, mimeType=mime)


def _text(text: str) -> types.TextContent:
    return types.TextContent(type="text", text=text)


# --- conversion ---------------------------------------------------------------

def test_image_block_becomes_an_image_and_a_placeholder():
    result = tool_call_result([_image()], is_error=False)
    assert result.images == [f"data:image/png;base64,{_PNG}"]
    assert result.content == "[image 1: image/png, 3 KB, attached for you to view]"
    assert _PNG not in result.content
    assert not result.is_error


def test_mixed_text_and_images_keep_their_order():
    result = tool_call_result(
        [_text("before"), _image(), _text("between"), _image(_JPEG, "image/jpeg")], is_error=False)
    assert result.content.splitlines() == [
        "before",
        "[image 1: image/png, 3 KB, attached for you to view]",
        "between",
        "[image 2: image/jpeg, 2 KB, attached for you to view]",
    ]
    assert result.images == [f"data:image/png;base64,{_PNG}", f"data:image/jpeg;base64,{_JPEG}"]
    assert _PNG not in result.content and _JPEG not in result.content


def test_non_image_and_unsupported_image_types_are_not_attached():
    svg = base64.b64encode(b"<svg/>").decode()
    result = tool_call_result([_image(svg, "image/svg+xml"), _image(_PNG, "text/html")],
                              is_error=False)
    assert result.images == []
    assert "image/svg+xml" in result.content and "unsupported image type" in result.content
    assert "text/html" in result.content
    assert _PNG not in result.content and svg not in result.content


def test_invalid_base64_is_not_attached():
    result = tool_call_result([_image("not base64!!")], is_error=False)
    assert result.images == []
    assert result.content == "[image 1: image/png, not attached: the data is not valid base64]"


def test_images_over_the_image_read_cap_are_dropped_with_a_placeholder(monkeypatch):
    monkeypatch.setattr(image_read, "MAX_IMAGE_B64_CHARS", len(_PNG) + len(_JPEG) - 1)
    result = tool_call_result([_image(), _image(_JPEG, "image/jpeg")], is_error=False)
    assert result.images == [f"data:image/png;base64,{_PNG}"]
    assert "image 2: image/jpeg, 2 KB, not attached: over the" in result.content
    assert _JPEG not in result.content


def test_at_most_max_images_are_attached():
    result = tool_call_result([_image() for _ in range(MCP_MAX_IMAGES + 2)], is_error=False)
    assert len(result.images) == MCP_MAX_IMAGES
    assert result.content.count("attached for you to view") == MCP_MAX_IMAGES
    assert result.content.count(f"at most {MCP_MAX_IMAGES} images per tool call") == 2


def test_audio_resources_links_and_unknown_blocks_are_compact_placeholders():
    blob = base64.b64encode(b"\x00" * 5000).decode()
    long_text = "x" * (MCP_RESOURCE_TEXT_CHARS + 10)
    blocks = [
        types.AudioContent(type="audio", data=blob, mimeType="audio/wav"),
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(
            uri="file:///notes.txt", mimeType="text/plain", text="hello notes")),
        types.EmbeddedResource(type="resource", resource=types.TextResourceContents(
            uri="file:///big.txt", text=long_text)),
        types.EmbeddedResource(type="resource", resource=types.BlobResourceContents(
            uri="file:///a.bin", mimeType="application/octet-stream", blob=blob)),
        types.EmbeddedResource(type="resource", resource=types.BlobResourceContents(
            uri="file:///shot.png", mimeType="image/png", blob=_PNG)),
        types.ResourceLink(type="resource_link", name="report", uri="file:///report.pdf",
                           mimeType="application/pdf"),
        types.TextContent.model_construct(type="hologram", text=""),
    ]
    result = tool_call_result(blocks, is_error=True)
    assert result.is_error
    assert "[audio: audio/wav, 5 KB, not shown: audio is not supported]" in result.content
    assert "[resource file:///notes.txt (text/plain)]\nhello notes" in result.content
    assert "[... 10 characters omitted]" in result.content
    assert long_text not in result.content
    assert ("[resource file:///a.bin: application/octet-stream, 5 KB, binary, not shown]"
            in result.content)
    assert ("[image 1: image/png, 3 KB, from resource file:///shot.png, attached for you to view]"
            in result.content)
    assert result.images == [f"data:image/png;base64,{_PNG}"]
    assert "[resource link: report <file:///report.pdf> (application/pdf)]" in result.content
    assert "[unsupported content block 'hologram' omitted]" in result.content
    assert blob not in result.content and _PNG not in result.content


def test_empty_result_still_reports_ok():
    assert tool_call_result([], is_error=False).content == '{"ok": true}'


# --- through McpRemoteTool and the agent loop ---------------------------------

class _Session:
    def __init__(self, blocks):
        self.blocks = blocks

    async def call_tool(self, name, arguments):
        return types.CallToolResult(content=self.blocks, isError=False)


def _screenshot_tool() -> McpRemoteTool:
    tool = McpRemoteTool(
        server_name="desk", tool_name="screenshot", description="take a screenshot",
        parameters={"type": "object", "properties": {}}, _session=_Session(
            [_text("Screen captured."), _image()]),
    )
    tool.name_override = "screenshot"
    return tool


async def test_remote_tool_returns_images_not_base64():
    result = await _screenshot_tool().execute({}, None, None)
    assert result.images == [f"data:image/png;base64,{_PNG}"]
    assert _PNG not in result.content
    assert "Screen captured." in result.content


async def _screenshot_reaches_the_model(root: Path) -> None:
    env = LocalEnvironment(workspace_root=root)
    model = ScriptModel(responses=[
        ModelResponse(content=None, tool_calls=[ToolCall(id="s", name="screenshot", arguments={})]),
        ModelResponse(content=None, tool_calls=[ToolCall(
            id="d", name="task_complete", arguments={"summary": "Looked at the screen and finished."})]),
    ])
    result = await DefaultAgent().run(
        task="look at the screen", model=model, env=env,
        tools=default_tools() + [_screenshot_tool()], config=AgentConfig(max_turns=5),
    )
    tool_msg = next(m for m in result.messages if m.role == Role.TOOL and m.name == "screenshot")
    assert _PNG not in tool_msg.content, "mcp image leaked into the transcript as base64 text"
    assert "[image 1: image/png" in tool_msg.content, "mcp image placeholder missing"
    images = [m for m in result.messages if m.role == Role.USER and m.images]
    assert [m.images for m in images] == [[f"data:image/png;base64,{_PNG}"]], (
        "mcp image never reached the model")
    assert result.messages.index(images[0]) > result.messages.index(tool_msg)
    # A vision model gets an image block; a model without vision gets the text only.
    vision = _message_to_litellm(images[0], include_images=True)
    assert vision["content"][1] == {"type": "image_url",
                                    "image_url": {"url": f"data:image/png;base64,{_PNG}"}}
    plain = _message_to_litellm(images[0], include_images=False)
    assert plain["content"] == "[1 image(s) returned by tools]"


def _stringify_blocks(mp):
    """The pre-#1201 conversion: every non-text block went through str(block)."""
    from garuda.types import ToolResult

    def old(content, *, is_error):
        parts = [getattr(b, "text", None) or str(b) for b in content]
        return ToolResult(tool_call_id="", content="\n".join(parts), is_error=is_error)

    mp.setattr(mcp_client, "tool_call_result", old)


def test_mcp_screenshot_reaches_a_vision_model_as_an_image(tmp_path):
    assert_catches(_screenshot_reaches_the_model,
                   Fault("mcp-image-stringified", _stringify_blocks, "leaked into the transcript"),
                   tmp_path)
