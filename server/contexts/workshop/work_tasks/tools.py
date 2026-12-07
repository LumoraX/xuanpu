"""办公执行工具：严禁把宿主进程内 ``LocalWorkspaceFS`` 读写工具交给引擎（底线 #9）。

旧版对本机沙盒将 ``taifeng.make_file_read_tool`` / ``make_file_write_tool`` 绑在宿主进程内的
``LocalWorkspaceFS`` 上，沙盒内进程可在路径检查与打开之间将子目录替换为符号链接，造成
TOCTOU 越界读写。现仅当沙盒后端非 ``local`` 且文件视图不是 ``LocalWorkspaceFS``（例如
Docker 容器内守护进程提供的 ``DaemonWorkspace``）时才暴露沙盒内文件工具；本机沙盒一律
只保留沙盒内执行的 ``shell_exec``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import taifeng

if TYPE_CHECKING:
    from server.kernel.runtime.sandbox import SandboxHandle


def _is_remote_sandbox_fs(handle: SandboxHandle) -> bool:
    """判断句柄是否提供沙盒进程内（非宿主 ``LocalWorkspaceFS``）的文件视图。"""
    return (
        handle.backend != "local"
        and handle.filesystem is not None
        and not isinstance(handle.filesystem, taifeng.LocalWorkspaceFS)
    )


def office_tools(handle: SandboxHandle, policy: taifeng.PermissionPolicy) -> list[taifeng.ToolSpec]:
    """按沙盒隔离边界构造办公工具：绝不暴露宿主 ``LocalWorkspaceFS`` 读写工具。"""
    tools: list[taifeng.ToolSpec] = []
    if _is_remote_sandbox_fs(handle):
        assert handle.filesystem is not None
        tools.append(taifeng.make_file_read_tool(workspace=handle.filesystem, policy=policy))
        tools.append(taifeng.make_file_write_tool(workspace=handle.filesystem, policy=policy))
    tools.append(
        taifeng.make_shell_exec_tool(
            policy=policy,
            cwd=handle.workspace_inside,
            env=handle.process_env(),
            executor=handle.executor,
            timeout_seconds=60,
            max_output_bytes=65536,
        )
    )
    return tools
