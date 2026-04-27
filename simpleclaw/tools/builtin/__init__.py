"""内置工具 —— 四个基础文件系统 / Shell 工具。

用法：
    from simpleclaw.tools.builtin import register_builtin_tools

    registry = ToolRegistry()
    register_builtin_tools(registry, workspace="/path/to/workspace")
"""

from simpleclaw.tools.builtin.edit import EditTool
from simpleclaw.tools.builtin.exec import ExecTool
from simpleclaw.tools.builtin.read import ReadTool
from simpleclaw.tools.builtin.write import WriteTool
from simpleclaw.tools.registry import ToolRegistry

__all__ = ["ReadTool", "WriteTool", "EditTool", "ExecTool", "register_builtin_tools"]


def register_builtin_tools(registry: ToolRegistry, workspace: str | None = None) -> None:
    """将全部四个内置工具注册到给定的注册表中。"""
    for tool_cls in (ReadTool, WriteTool, EditTool, ExecTool):
        registry.register(tool_cls(workspace=workspace))
