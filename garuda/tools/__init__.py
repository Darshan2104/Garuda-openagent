from __future__ import annotations

# NB: `garuda.mcp.client` is imported lazily inside build_toolkit / __getattr__.
# Importing it here would create a cycle: mcp.client -> tools.protocol -> tools
# (package __init__) -> mcp.client (partially initialized).
import logging
import os
from typing import TYPE_CHECKING

from garuda.tools.background import BashBackgroundTool, KillTaskTool, TaskOutputTool
from garuda.tools.bash import BashTool
from garuda.tools.buffer_tools import (
    BufferGrepTool,
    BufferListTool,
    BufferQueryTool,
    BufferSliceTool,
)
from garuda.tools.code_cell import CodeCellTool
from garuda.tools.collection import DelegateCollectionTool, SubmitCollectionTool
from garuda.tools.contract import ContractTool
from garuda.tools.debug import DebugControlTool, DebugInspectTool, DebugLaunchTool, DebugVariablesTool
from garuda.tools.documents import ReadPdfTool, ReadSpreadsheetTool
from garuda.tools.edit import EditTool
from garuda.tools.files import ReadFileTool, WriteFileTool
from garuda.tools.goal import UpdateGoalTool
from garuda.tools.image_read import ImageReadTool
from garuda.tools.multi_edit import MultiEditTool
from garuda.tools.protocol import EXPLICIT_TOOL_ATTR, Tool, ToolEffect, tool_effect
from garuda.tools.python_codemod import PythonCodemodTool
from garuda.tools.registry import (
    ToolRegistry,
    builtin_registry,
    list_tool_names,
    register_tool,
    tools_for_names,
)
from garuda.tools.search import GlobTool, GrepTool, LsTool
from garuda.tools.subagent import InvokeSubagentTool
from garuda.tools.task_complete import TaskCompleteTool
from garuda.tools.tmux import TmuxCaptureTool, TmuxExecTool
from garuda.tools.todo import TodoTool
from garuda.tools.web import WebFetchTool, WebSearchTool

if TYPE_CHECKING:
    from garuda.mcp.client import McpClientManager
    from garuda.mcp.config import McpServerConfig

logger = logging.getLogger(__name__)

# Above this many MCP tools, expose them lazily via search_tool/use_tool instead of
# injecting every schema into the prompt (keeps requests token-lean). Overridable
# per-call or via the env var; a very high value effectively disables lazy mode.
DEFAULT_MCP_MAX_DIRECT_TOOLS = 10


def _default_lazy_threshold() -> int:
    try:
        return int(os.environ.get("GARUDA_MCP_MAX_DIRECT_TOOLS", DEFAULT_MCP_MAX_DIRECT_TOOLS))
    except (TypeError, ValueError):
        return DEFAULT_MCP_MAX_DIRECT_TOOLS

__all__ = [
    "BashBackgroundTool",
    "BashTool",
    "BufferGrepTool",
    "BufferListTool",
    "BufferQueryTool",
    "BufferSliceTool",
    "EditTool",
    "KillTaskTool",
    "TaskOutputTool",
    "GlobTool",
    "GrepTool",
    "ImageReadTool",
    "InvokeSubagentTool",
    "LsTool",
    "McpClientManager",
    "MultiEditTool",
    "PythonCodemodTool",
    "ReadFileTool",
    "ReadPdfTool",
    "ReadSpreadsheetTool",
    "ContractTool",
    "DelegateCollectionTool",
    "TaskCompleteTool",
    "SubmitCollectionTool",
    "TmuxCaptureTool",
    "TmuxExecTool",
    "TodoTool",
    "ToolRegistry",
    "ToolEffect",
    "UpdateGoalTool",
    "WebFetchTool",
    "WebSearchTool",
    "WriteFileTool",
    "build_toolkit",
    "builtin_registry",
    "default_tools",
    "list_tool_names",
    "register_tool",
    "tools_for_names",
    "tool_effect",
]


def _bootstrap_registry() -> None:
    for tool in [
        BashTool(),
        DebugLaunchTool(),
        DebugInspectTool(),
        DebugVariablesTool(),
        DebugControlTool(),
        CodeCellTool(),
        BashBackgroundTool(),
        TaskOutputTool(),
        KillTaskTool(),
        ReadFileTool(),
        WriteFileTool(),
        EditTool(),
        MultiEditTool(),
        PythonCodemodTool(),
        GrepTool(),
        GlobTool(),
        LsTool(),
        TodoTool(),
        UpdateGoalTool(),
        ContractTool(),
        WebFetchTool(),
        WebSearchTool(),
        TaskCompleteTool(),
        TmuxExecTool(),
        TmuxCaptureTool(),
        ImageReadTool(),
        ReadPdfTool(),
        ReadSpreadsheetTool(),
        InvokeSubagentTool(),
        BufferGrepTool(),
        BufferSliceTool(),
        BufferListTool(),
        BufferQueryTool(),
    ]:
        register_tool(tool, replace=True)


_bootstrap_registry()


def default_tools() -> list[Tool]:
    return tools_for_names(
        [
            "bash",
            "bash_background",
            "task_output",
            "kill_task",
            "read_file",
            "write_file",
            "edit",
            "multi_edit",
            "grep",
            "glob",
            "ls",
            "todo",
            "update_goal",
            "contract",
            "web_fetch",
            "web_search",
            "buffer_grep",
            "buffer_slice",
            "buffer_list",
            "buffer_query",
            "tmux_exec",
            "tmux_capture",
            "image_read",
            "read_pdf",
            "read_spreadsheet",
            "invoke_subagent",
            "task_complete",
        ]
    )


def _resolve_project_tools(workspace, override: bool | None) -> list[Tool]:
    """Load `.agent/tools/*.py` custom tools when opt-in is enabled.

    ``override`` (a CLI/SDK flag) wins over the ``settings.yaml`` value when set;
    ``None`` defers to the project's ``load_project_tools`` setting. Importing the
    modules executes repo code, hence the opt-in gate.
    """
    from garuda.config.agent_home import resolve_agent_home

    home = resolve_agent_home(workspace)
    enabled = home.load_project_tools if override is None else override
    if not enabled:
        return []
    from garuda.tools.project_loader import load_project_tools

    tools = load_project_tools(home.tools_dirs)
    if tools:
        logger.warning(
            "Loaded %d project tool(s) from .agent/tools (load_project_tools enabled): %s",
            len(tools),
            ", ".join(t.name for t in tools),
        )
    return tools


async def build_toolkit(
    names: list[str] | None,
    mcp_config_path: str | list[str] | None = None,
    *,
    extra_tools: list[Tool] | None = None,
    registry: "ToolRegistry | None" = None,
    workspace: str | None = None,
    load_project_tools: bool | None = None,
    mcp_servers: list[str] | None = None,
    lazy_mcp_threshold: int | None = None,
    mcp_user_paths: list[str] | tuple[str, ...] = (),
    mcp_configs: tuple[McpServerConfig, ...] | None = None,
    copy_of: str | None = None,
) -> tuple[list[Tool], "McpClientManager | None"]:
    """Resolve a run's tool list from names, custom tools, and MCP servers.

    Built-ins resolve from the shared base registry. When ``extra_tools`` (custom
    tools) are given, ``workspace`` yields opt-in ``.agent/tools`` modules, or an
    explicit ``registry`` is passed — selection happens against a per-run *layer*
    so these additions never mutate the shared base or leak into other runs.

    With ``workspace``, MCP servers defined by the project's own config files
    start only with a user trust grant; ``mcp_user_paths`` names config files the
    user chose explicitly, which are never treated as project content. ``copy_of``
    is the flow workspace whose grants cover ``workspace``, a flow's own copy of it.
    """
    from garuda.mcp.client import McpClientManager

    explicit: list[Tool] = []
    if registry is None:
        explicit = list(extra_tools or [])
        if workspace is not None:
            explicit += _resolve_project_tools(workspace, load_project_tools)
        if explicit:
            registry = builtin_registry().layer()
            for tool in explicit:
                # Marked so the second allowlist pass in `run_state._filter_tools`
                # keeps it too. Without the mark the tool survived here and was
                # dropped there, which is the same silent no-op one layer down.
                try:
                    setattr(tool, EXPLICIT_TOOL_ATTR, True)
                except AttributeError:
                    # A slotted or frozen tool object; it still works, it just
                    # cannot carry the mark past a restrictive profile.
                    logger.debug("Could not mark %s as explicit", tool.name)
                registry.register(tool, replace=True)
        else:
            registry = builtin_registry()
    tools = registry.select(names)
    # A profile's `tools:` list selects among *discovered* tools. It must not filter
    # out one the caller handed in, because both ways of doing that are already an
    # explicit act: `SoftwareAgent.register_tool(t)` is code the user wrote, and
    # `.agent/tools` requires the `--load-project-tools` opt-in that crosses a trust
    # boundary. Filtering them made both documented extension points silent no-ops on
    # every shipped profile — `build` lists 27 tools, so a registered tool was loaded,
    # logged as loaded, and then dropped before the model ever saw it. Using either
    # feature meant also authoring a profile that re-lists all 27 built-ins.
    #
    # Only additive: a name the allowlist already selected is left as `select`
    # returned it (the layer registered it with replace=True, so that entry is
    # already the caller's override).
    if explicit and names is not None:
        selected = {tool.name for tool in tools}
        added = [tool for tool in explicit if tool.name not in selected]
        if added:
            tools = tools + added
            logger.info(
                "Custom tool(s) not in the profile's tools list, included because they "
                "were provided explicitly: %s",
                ", ".join(tool.name for tool in added),
            )
    manager: McpClientManager | None = None
    # Accept either a single path (back-compat) or an ordered list of paths to
    # merge (project + global). Empty/None means MCP stays disabled.
    if isinstance(mcp_config_path, str):
        paths = [mcp_config_path]
    else:
        paths = [p for p in (mcp_config_path or []) if p]
    if paths or mcp_configs:
        if mcp_configs is not None:
            if paths:
                raise ValueError("choose resolved MCP configurations or paths")
            manager = McpClientManager(workspace=workspace)
            await manager.start(list(mcp_configs))
        else:
            manager = await McpClientManager.from_paths(
                paths,
                allowed_servers=mcp_servers,
                workspace=workspace,
                user_paths=mcp_user_paths,
                **({"copy_of": copy_of} if copy_of is not None else {}),
            )
        mcp_tools = manager.get_tools()
        threshold = lazy_mcp_threshold if lazy_mcp_threshold is not None else _default_lazy_threshold()
        if len(mcp_tools) > threshold:
            # Too many to list up front: expose them lazily so the prompt stays lean.
            from garuda.tools.discovery import SearchToolTool, UseToolTool

            shared = {t.name: t for t in mcp_tools}
            tools = tools + [SearchToolTool(shared), UseToolTool(shared)]
            logger.info(
                "MCP: %d tools exceed the direct-exposure threshold (%d); exposing via "
                "search_tool/use_tool to keep the prompt lean.",
                len(mcp_tools),
                threshold,
            )
        else:
            tools = tools + mcp_tools
    return tools, manager


def __getattr__(name: str):
    # Lazy re-export so `from garuda.tools import McpClientManager` still works
    # without eagerly importing mcp.client at package load (avoids the cycle).
    if name == "McpClientManager":
        from garuda.mcp.client import McpClientManager

        return McpClientManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
