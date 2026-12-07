"""办公执行工具：只暴露沙盒内 ``shell_exec``，严禁把宿主进程内文件系统工具交给引擎（底线 #9）。

旧版将 ``taifeng.make_file_read_tool`` / ``make_file_write_tool`` 绑在宿主进程内的
``LocalWorkspaceFS`` 上，沙盒内进程可在路径检查与打开之间将子目录替换为符号链接，造成
TOCTOU 越界读写。现与 L9 ``SandboxJobExecutor`` 对齐，只保留沙盒内执行的 ``shell_exec``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import taifeng

if TYPE_CHECKING:
    from server.kernel.runtime.sandbox import SandboxHandle


def office_tools(handle: SandboxHandle, policy: taifeng.PermissionPolicy) -> list[taifeng.ToolSpec]:
    """只提供沙盒内 ``shell_exec`` 工具，环境仅含显式最小集合。"""
    return [
        taifeng.make_shell_exec_tool(
            policy=policy,
            cwd=handle.workspace_inside,
            env=handle.process_env(),
            executor=handle.executor,
            timeout_seconds=60,
            max_output_bytes=65536,
        ),
    ]
