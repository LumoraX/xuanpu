"""底线 #9 回归测试：``office_tools`` 绝不再暴露基于宿主 ``LocalWorkspaceFS`` 的读写文件工具。"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import taifeng

from server.contexts.workshop.work_tasks.tools import office_tools
from server.kernel.gate.approval import build_policy
from server.kernel.runtime.sandbox import SandboxHandle

TOOLS_FILE = Path(__file__).resolve().parents[3] / "server/contexts/workshop/work_tasks/tools.py"


class _DummyExecutor:
    """占位执行器（构造工具规格不启动进程）。"""

    async def start(self, spec: taifeng.CommandSpec) -> Any:
        raise AssertionError(f"本测不启动进程：{spec}")


def test_office_tools_only_exposes_sandboxed_shell_exec(tmp_path: Path) -> None:
    """``office_tools`` 只交回 ``shell_exec``，不含 ``file_read`` / ``file_write`` 等宿主文件工具。"""
    handle = SandboxHandle(
        executor=_DummyExecutor(),
        workspace=tmp_path,
        workspace_inside=str(tmp_path),
        backend="local",
        filesystem=taifeng.LocalWorkspaceFS(tmp_path),
    )
    policy = build_policy("relaxed", workspace_root=handle.workspace_inside)
    tools = office_tools(handle, policy)
    names = {tool.name for tool in tools}
    assert names == {"shell_exec"}
    assert not names & {"file_read", "file_write", "file_edit", "list_dir", "glob", "grep"}


def test_work_tasks_tools_source_has_no_host_file_tool_factories() -> None:
    """静态检查 ``work_tasks/tools.py`` 不再引用 ``make_file_read_tool`` 或 ``make_file_write_tool``。"""
    tree = ast.parse(TOOLS_FILE.read_text(encoding="utf-8"))
    attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    forbidden = {"make_file_read_tool", "make_file_write_tool", "make_file_edit_tool"}
    assert not (attrs | names) & forbidden
