"""How tool results enter the native conversation: bounded, and keeping the useful end.

Covers the head+tail spill preview (tail-heavy for failures), the inline ceiling
and explicit read_file windows, capped task_complete rejection feedback, and the
memo's "unchanged, see above" pointer with its full-content fallback.
"""

from pathlib import Path

from garuda.context.condenser import microcompact_messages
from garuda.context.manager import ContextManager
from garuda.context.shaper import DEFAULT_MAX_OUTPUT_BYTES
from garuda.core.action_memo import ActionMemo
from garuda.core.buffer import (
    PREVIEW_ERROR_HEAD_LINES,
    PREVIEW_ERROR_TAIL_LINES,
    PREVIEW_HEAD_LINES,
    PREVIEW_MAX_CHARS,
    PREVIEW_TAIL_LINES,
    ToolOutputBuffer,
    format_buffer_stub,
    make_preview,
)
from garuda.core.completion import REJECTION_FEEDBACK_MAX_BYTES, CompletionGate
from garuda.core.events import EventStore
from garuda.core.loop import DefaultAgent
from garuda.model.protocol import ModelResponse
from garuda.model.script_model import ScriptModel
from garuda.tools import default_tools
from garuda.tools.files import DEFAULT_READ_LIMIT
from garuda.types import AgentConfig, Message, Role, ToolCall
from garuda.workspace.local import LocalEnvironment

# Marker lines and "[clipped]" tags ride on top of the char budget.
_PREVIEW_SLACK = 400


def _numbered(n: int) -> str:
    return "\n".join(f"row {i:04d} payload" for i in range(1, n + 1))


# --- 1. spill preview keeps head and tail -------------------------------------


def test_preview_keeps_head_and_tail_with_a_paging_marker():
    preview = make_preview(_numbered(500), buffer_id="buf_x")
    lines = preview.splitlines()
    assert lines[0] == "row 0001 payload"
    assert lines[PREVIEW_HEAD_LINES - 1] == f"row {PREVIEW_HEAD_LINES:04d} payload"
    first, last = PREVIEW_HEAD_LINES + 1, 500 - PREVIEW_TAIL_LINES
    marker = lines[PREVIEW_HEAD_LINES]
    assert f"{last - first + 1} lines omitted ({first}-{last} of 500)" in marker
    assert 'buffer_slice(buffer_id="buf_x", start_line=' in marker and "buffer_grep" in marker
    assert lines[-1] == "row 0500 payload"
    assert len(lines) == PREVIEW_HEAD_LINES + 1 + PREVIEW_TAIL_LINES
    assert "row 0250 payload" not in preview


def test_preview_leans_on_the_tail_for_failures():
    ok = make_preview(_numbered(500))
    failed = make_preview(_numbered(500), is_error=True)
    assert PREVIEW_ERROR_TAIL_LINES > PREVIEW_TAIL_LINES
    assert PREVIEW_ERROR_HEAD_LINES < PREVIEW_HEAD_LINES
    deep_tail = f"row {500 - PREVIEW_ERROR_TAIL_LINES + 1:04d} payload"
    assert deep_tail in failed and deep_tail not in ok
    late_head = f"row {PREVIEW_HEAD_LINES:04d} payload"
    assert late_head in ok and late_head not in failed


def test_preview_is_bounded_for_long_lines_and_short_output_is_whole():
    wide = "\n".join("x" * 10_000 for _ in range(200))
    assert len(make_preview(wide)) <= PREVIEW_MAX_CHARS + _PREVIEW_SLACK
    assert len(make_preview(wide, is_error=True)) <= PREVIEW_MAX_CHARS + _PREVIEW_SLACK
    blob = "y" * 50_000  # one minified line: split by characters, not lines
    preview = make_preview(blob, buffer_id="buf_b")
    assert len(preview) <= PREVIEW_MAX_CHARS + _PREVIEW_SLACK
    assert 'start_char=' in preview and 'buffer_id="buf_b"' in preview
    short = _numbered(10)
    assert make_preview(short) == short


def test_stub_shows_the_failure_summary_at_the_end(tmp_path: Path):
    buffer = ToolOutputBuffer("s", root=tmp_path / "buffers")
    log = _numbered(2000) + "\nFAILED tests/test_x.py::test_y - AssertionError\n=== 1 failed ==="
    stub = format_buffer_stub(buffer.store("buf_log", log, tool_name="bash", is_error=True))
    assert stub.startswith("[buffer:buf_log") and "exit=error" in stub
    assert "first and last lines" in stub
    assert stub.rstrip().endswith("=== 1 failed ===")
    assert "FAILED tests/test_x.py::test_y" in stub
    assert len(stub) < PREVIEW_MAX_CHARS + 1000
    assert buffer.read("buf_log") == log  # nothing lost


async def test_failed_bash_spill_reaches_the_model_with_its_tail(tmp_path: Path):
    command = "for i in $(seq 1 3000); do echo noise line $i; done; echo 'SUMMARY: 2 failed'; exit 1"
    result = await DefaultAgent().run(
        task="run it",
        model=ScriptModel(responses=[
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="b1", name="bash", arguments={"command": command})]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="done", name="task_complete", arguments={"summary": "Ran it."})]),
        ]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        config=AgentConfig(max_turns=4, enable_verifier=False),
    )
    stub = next(m for m in result.messages if m.role == Role.TOOL and m.name == "bash").content
    assert stub.startswith("[buffer:") and "exit=error" in stub
    assert "SUMMARY: 2 failed" in stub
    assert "lines omitted" in stub


# --- 2. inline ceiling and read windows ---------------------------------------


def test_inline_ceiling_defaults_agree():
    from garuda.agents.loader import AgentProfile
    from garuda.core.buffer import DEFAULT_THRESHOLD_BYTES

    assert DEFAULT_MAX_OUTPUT_BYTES == 16_384
    assert AgentConfig().max_output_bytes == DEFAULT_MAX_OUTPUT_BYTES
    assert AgentConfig().buffer_threshold_bytes == DEFAULT_MAX_OUTPUT_BYTES
    assert DEFAULT_THRESHOLD_BYTES == DEFAULT_MAX_OUTPUT_BYTES
    assert AgentProfile.max_output_bytes == DEFAULT_MAX_OUTPUT_BYTES


async def _read(tmp_path: Path, arguments: dict, **config) -> str:
    result = await DefaultAgent().run(
        task="read",
        model=ScriptModel(responses=[
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="r1", name="read_file", arguments=arguments)]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="done", name="task_complete", arguments={"summary": "Read it."})]),
        ]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        config=AgentConfig(max_turns=4, enable_verifier=False, **config),
    )
    return next(m for m in result.messages if m.role == Role.TOOL and m.name == "read_file").content


def _source_file(tmp_path: Path, lines: int, wide: bool = True) -> None:
    # Wide: ~64 bytes per numbered line. Narrow: ~50, the measured source average.
    tail = "compute(alpha, beta, gamma)  # note" if wide else "compute(a, b, c)  # n"
    body = "\n".join(f"    value_{i:05d} = {tail}" for i in range(lines))
    (tmp_path / "mod.py").write_text(body + "\n")


async def test_default_read_returns_a_full_first_page_inline(tmp_path: Path):
    _source_file(tmp_path, 1500, wide=False)
    content = await _read(tmp_path, {"path": "mod.py"})
    assert not content.startswith("[buffer:")
    assert f"value_{DEFAULT_READ_LIMIT - 1:05d}" in content
    assert f"value_{DEFAULT_READ_LIMIT:05d}" not in content
    assert f"continue with offset={DEFAULT_READ_LIMIT + 1}" in content


async def test_explicit_read_window_above_the_ceiling_stays_inline(tmp_path: Path):
    _source_file(tmp_path, 1500)
    content = await _read(tmp_path, {"path": "mod.py", "offset": 101, "limit": 400})
    assert DEFAULT_MAX_OUTPUT_BYTES < len(content.encode()) < 2 * DEFAULT_MAX_OUTPUT_BYTES
    assert not content.startswith("[buffer:")
    assert "value_00100" in content and "value_00499" in content
    assert "continue with offset=501" in content


async def test_oversized_read_window_is_still_spilled(tmp_path: Path):
    _source_file(tmp_path, 1500)
    content = await _read(tmp_path, {"path": "mod.py", "limit": 1500})
    assert content.startswith("[buffer:")
    assert "value_01499" in content  # the tail of the window is in the preview


async def test_buffer_list_after_a_spilled_read_lists_the_new_buffer(tmp_path: Path):
    """buffer_list -> spilled read_file -> buffer_list runs again (#1019)."""
    _source_file(tmp_path, 1500)
    result = await DefaultAgent().run(
        task="read",
        model=ScriptModel(responses=[
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="c1", name="buffer_list", arguments={})]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="c2", name="read_file", arguments={"path": "mod.py", "limit": 1500})]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="c3", name="buffer_list", arguments={})]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="done", name="task_complete", arguments={"summary": "Listed."})]),
        ]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        config=AgentConfig(max_turns=6, enable_verifier=False),
    )
    tool = {m.tool_call_id: m.content for m in result.messages if m.role == Role.TOOL}
    assert tool["c2"].startswith("[buffer:")
    buffer_id = tool["c2"].split("[buffer:", 1)[1].split(" ", 1)[0]
    assert buffer_id not in tool["c1"]
    assert not tool["c3"].startswith("[unchanged]") and "[cached]" not in tool["c3"]
    assert buffer_id in tool["c3"]
    assert result.metadata["action_memo"]["cache_hits"] == 0


# --- 3. rejected completion feedback is capped --------------------------------


def _gate(tmp_path: Path, buffer: ToolOutputBuffer | None) -> CompletionGate:
    context = ContextManager(model=None, buffer=buffer)
    return CompletionGate(
        task="t", config=AgentConfig(enable_verifier=False), context=context,
        env=LocalEnvironment(workspace_root=tmp_path), events=EventStore(), tool_map={},
    )


def _failed_check_feedback() -> str:
    stdout = _numbered(4000) + "\nE   AssertionError: expected 3 got 4\n=== 1 failed in 0.2s ==="
    return (f"Verification command failed (exit 1): pytest -q\n"
            f"stdout: {stdout}\nstderr: ")


def test_rejection_feedback_is_capped_with_full_text_in_buffer(tmp_path: Path):
    buffer = ToolOutputBuffer("s", root=tmp_path / "buffers")
    gate = _gate(tmp_path, buffer)
    feedback = _failed_check_feedback()
    gate._reject(ToolCall(id="tc", name="task_complete", arguments={}), feedback)
    message = gate.context.get_messages()[-1]
    assert message.role == Role.TOOL and message.tool_call_id == "tc"
    assert len(message.content.encode()) <= REJECTION_FEEDBACK_MAX_BYTES
    assert message.content.startswith("[buffer:") and "exit=error" in message.content
    assert "Verification command failed (exit 1): pytest -q" in message.content
    assert "=== 1 failed in 0.2s ===" in message.content
    assert "AssertionError: expected 3 got 4" in message.content
    buffer_id = message.content.split("[buffer:", 1)[1].split(" ", 1)[0]
    assert buffer.read(buffer_id) == feedback
    assert message.metadata["artifact_capture"]["owner"]["reference"] == buffer_id


def test_rejection_feedback_without_buffer_is_head_tail_shaped(tmp_path: Path):
    gate = _gate(tmp_path, None)
    gate._reject(ToolCall(id="tc", name="task_complete", arguments={}), _failed_check_feedback())
    content = gate.context.get_messages()[-1].content
    assert len(content.encode()) <= REJECTION_FEEDBACK_MAX_BYTES + 100
    assert "...[truncated" in content and content.endswith("stderr: ")
    assert "=== 1 failed in 0.2s ===" in content


def test_short_rejection_feedback_is_untouched(tmp_path: Path):
    gate = _gate(tmp_path, ToolOutputBuffer("s", root=tmp_path / "buffers"))
    gate._reject(ToolCall(id="tc", name="task_complete", arguments={}), "Completion rejected: no.")
    assert gate.context.get_messages()[-1].content == "Completion rejected: no."


# --- 4. read-dedup pointer ----------------------------------------------------


def _read_call(call_id: str) -> ToolCall:
    return ToolCall(id=call_id, name="read_file", arguments={"path": "a.py"})


def _transcript_with_first_read(content: str) -> ContextManager:
    context = ContextManager(model=None)
    context.seed([Message(role=Role.SYSTEM, content="sys"), Message(role=Role.USER, content="task")])
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[_read_call("first")]))
    context.append(Message(role=Role.TOOL, content=content, name="read_file", tool_call_id="first"))
    return context


def test_repeat_read_is_a_pointer_while_the_result_is_live():
    content = "1\tprint('hello')\n" * 300
    context = _transcript_with_first_read(content)
    memo = ActionMemo()
    signature, _ = memo.observe(_read_call("first"))
    memo.record(_read_call("first"), signature, content, False)

    signature, _ = memo.observe(_read_call("again"))
    hit = memo.lookup_result(_read_call("again"), signature, in_context=context.holds_tool_result)
    assert hit is not None and hit.tool_call_id == "again"
    assert hit.content.startswith("[unchanged]") and "(call first)" in hit.content
    assert "print('hello')" not in hit.content
    assert len(hit.content) < 300


def test_repeat_read_falls_back_to_full_content_after_pruning():
    content = "1\tprint('hello')\n" * 300
    context = _transcript_with_first_read(content)
    memo = ActionMemo()
    signature, _ = memo.observe(_read_call("first"))
    memo.record(_read_call("first"), signature, content, False)
    # Two later turns push the first read out of the recent window; prune it.
    for n in range(2):
        call = ToolCall(id=f"t{n}", name="think", arguments={})
        context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[call]))
        context.append(Message(role=Role.TOOL, content="ok", name="think", tool_call_id=f"t{n}"))
    assert microcompact_messages(context._messages, keep_recent_turns=1, prune_min_chars=10) >= 1
    assert not context.holds_tool_result("first", content)

    signature, _ = memo.observe(_read_call("again"))
    hit = memo.lookup_result(_read_call("again"), signature, in_context=context.holds_tool_result)
    assert hit is not None and hit.content.startswith(content) and "[cached]" in hit.content

    # The full copy just served is now the live one: a further repeat points at it.
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[_read_call("again")]))
    context.append(Message(role=Role.TOOL, content=hit.content, name="read_file", tool_call_id="again"))
    signature, _ = memo.observe(_read_call("third"))
    third = memo.lookup_result(_read_call("third"), signature, in_context=context.holds_tool_result)
    assert third.content.startswith("[unchanged]") and "(call again)" in third.content


def test_rewritten_or_missing_result_is_not_live():
    content = "body\n" * 50
    context = _transcript_with_first_read(content)
    assert context.holds_tool_result("first", content)
    assert not context.holds_tool_result("first", content + "x")  # elided / rewritten
    assert not context.holds_tool_result("other", content)  # summarized away
    assert not context.holds_tool_result("", content)


def test_lookup_without_a_context_probe_keeps_the_full_cached_copy():
    memo = ActionMemo()
    signature, _ = memo.observe(_read_call("first"))
    memo.record(_read_call("first"), signature, "contents", False)
    signature, _ = memo.observe(_read_call("again"))
    hit = memo.lookup_result(_read_call("again"), signature)
    assert hit.content.startswith("contents") and "[cached]" in hit.content


async def test_repeat_read_in_a_run_returns_the_pointer(tmp_path: Path):
    (tmp_path / "a.py").write_text("print('hello')\n" * 20)
    result = await DefaultAgent().run(
        task="read twice",
        model=ScriptModel(responses=[
            ModelResponse(content=None, tool_calls=[_read_call("first")]),
            ModelResponse(content=None, tool_calls=[_read_call("second")]),
            ModelResponse(content=None, tool_calls=[
                ToolCall(id="done", name="task_complete", arguments={"summary": "Read it."})]),
        ]),
        env=LocalEnvironment(workspace_root=tmp_path), tools=default_tools(),
        config=AgentConfig(max_turns=5, enable_verifier=False),
    )
    reads = [m for m in result.messages if m.role == Role.TOOL and m.name == "read_file"]
    assert "print('hello')" in reads[0].content
    assert reads[1].content.startswith("[unchanged]") and "print('hello')" not in reads[1].content


# --- 5. review follow-ups ---------------------------------------------------------


def test_clipped_preview_reports_every_omitted_char_and_its_range():
    wide = "\n".join(f"{i:02d}" + "x" * 10_000 for i in range(40))
    preview = make_preview(wide, buffer_id="buf_w")
    marker = next(line for line in preview.splitlines() if "omitted" in line)
    start = int(marker.split("start_char=")[1].split(",")[0])
    end = int(marker.split("end_char=")[1].split(")")[0])
    assert f"{end - start} of {len(wide)} chars omitted" in marker
    assert end - start > 0.9 * len(wide)  # the truth: nearly everything is missing
    assert "of 40)" in marker
    head, _, tail = preview.partition(f"\n{marker}\n")
    assert head + wide[start:end] + tail == wide  # the named range is exactly the gap


def test_spill_is_skipped_when_the_stub_would_outgrow_the_output(tmp_path: Path):
    from garuda.core.buffer import stub_saves_space

    # A pressure-shrunk threshold (2 KB) below a 32-line, ~2.5 KB output.
    small = "\n".join(f"line {i:02d} " + "z" * 70 for i in range(32))
    assert 2048 < len(small) < PREVIEW_MAX_CHARS
    stub = format_buffer_stub(ToolOutputBuffer("s", root=tmp_path / "b").store("buf_s", small))
    assert len(stub) > len(small)  # what the old path put in context
    assert not stub_saves_space(small, "buf_s")
    assert stub_saves_space(_numbered(2000), "buf_s")


async def test_small_output_over_a_tiny_threshold_stays_inline(tmp_path: Path):
    (tmp_path / "small.py").write_text("\n".join(f"# {i:02d} " + "z" * 70 for i in range(30)) + "\n")
    content = await _read(tmp_path, {"path": "small.py"}, buffer_threshold_bytes=2048)
    assert len(content.encode()) > 2048
    assert not content.startswith("[buffer:") and "# 29 " in content


async def test_lowered_buffer_threshold_caps_explicit_read_windows(tmp_path: Path):
    _source_file(tmp_path, 1500)
    content = await _read(tmp_path, {"path": "mod.py", "limit": 100}, buffer_threshold_bytes=4096)
    assert content.startswith("[buffer:")  # ~6.4 KB window, over the user's 4 KB


def test_offset_zero_is_an_explicit_read_window():
    from garuda.core.tool_runner import _explicit_read_window

    assert _explicit_read_window(ToolCall(id="a", name="read_file", arguments={"path": "x", "offset": 0}))
    assert not _explicit_read_window(ToolCall(id="b", name="read_file", arguments={"path": "x"}))
    assert not _explicit_read_window(
        ToolCall(id="c", name="read_file", arguments={"path": "x", "tail": False, "offset": None}))


def _transcript_with_pointer(content: str) -> tuple[ContextManager, str]:
    context = _transcript_with_first_read(content)
    memo = ActionMemo()
    signature, _ = memo.observe(_read_call("first"))
    memo.record(_read_call("first"), signature, content, False)
    signature, _ = memo.observe(_read_call("again"))
    hit = memo.lookup_result(_read_call("again"), signature, in_context=context.holds_tool_result)
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[_read_call("again")]))
    context.append(Message(role=Role.TOOL, content=hit.content, name="read_file", tool_call_id="again"))
    return context, hit.content


def _later_turns(context: ContextManager, n: int = 2) -> None:
    for i in range(n):
        call = ToolCall(id=f"t{i}", name="think", arguments={})
        context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[call]))
        context.append(Message(role=Role.TOOL, content="ok", name="think", tool_call_id=f"t{i}"))


def _pointer(messages: list[Message]) -> Message:
    return next(m for m in messages if m.role == Role.TOOL and m.tool_call_id == "again")


def test_pointer_is_retired_when_microcompact_prunes_its_target():
    context, live = _transcript_with_pointer("1\tprint('hello')\n" * 300)
    assert "still in the conversation above" in live
    _later_turns(context)
    # Default-sized threshold: the ~200-char pointer is itself never pruned.
    assert microcompact_messages(context._messages, keep_recent_turns=1, prune_min_chars=500) >= 1
    pointer = _pointer(context._messages).content
    assert pointer.startswith("[unchanged] Identical ")  # prefix other code keys on
    assert "still in the conversation above" not in pointer
    assert "no longer above" in pointer and "Re-run" in pointer


def test_pointer_is_kept_while_its_target_survives_a_prune():
    content = "1\tprint('hello')\n" * 300
    context = ContextManager(model=None)
    context.seed([Message(role=Role.SYSTEM, content="sys"), Message(role=Role.USER, content="task")])
    bulky = ToolCall(id="old", name="bash", arguments={"command": "make"})
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[bulky]))
    context.append(Message(role=Role.TOOL, content="log\n" * 500, name="bash", tool_call_id="old"))
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[_read_call("first")]))
    context.append(Message(role=Role.TOOL, content=content, name="read_file", tool_call_id="first"))
    memo = ActionMemo()
    signature, _ = memo.observe(_read_call("first"))
    memo.record(_read_call("first"), signature, content, False)
    signature, _ = memo.observe(_read_call("again"))
    live = memo.lookup_result(_read_call("again"), signature, in_context=context.holds_tool_result).content
    context.append(Message(role=Role.ASSISTANT, content="", tool_calls=[_read_call("again")]))
    context.append(Message(role=Role.TOOL, content=live, name="read_file", tool_call_id="again"))
    _later_turns(context)
    # Only the old build log falls outside the window; the read itself is recent.
    assert microcompact_messages(context._messages, keep_recent_turns=4, prune_min_chars=10) == 1
    assert context.holds_tool_result("first", content)
    assert _pointer(context._messages).content == live


def test_pointer_is_retired_when_summarization_drops_its_target():
    from garuda.context.condenser import _rebuild_with_summary

    context, _ = _transcript_with_pointer("1\tprint('hello')\n" * 300)
    # Keep the pointer's own turn, drop the first read into the summary.
    rebuilt = _rebuild_with_summary(context._messages, "summary", keep_recent_turns=1)
    pointer = _pointer(rebuilt).content
    assert all(m.tool_call_id != "first" for m in rebuilt)
    assert pointer.startswith("[unchanged] Identical ") and "no longer above" in pointer
