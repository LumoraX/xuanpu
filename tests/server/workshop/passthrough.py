"""仅测试用：不隔离的「沙盒」供给方。

本机测试环境套不上真沙盒（沙盒里再开 sandbox-exec 不行），执行器的步骤又要真起进程验证，
所以这里用 ``taifeng.LocalCommandExecutor`` 直接起子进程，外面套 ``ProcessTrackingExecutor``
以便关闭时强杀。生产代码不得引用本模块（有测试扫 ``server/``）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import taifeng

from server.kernel.errors import RuntimeUnavailableError
from server.kernel.runtime.sandbox import ProcessTrackingExecutor, SandboxHandle

if TYPE_CHECKING:
    from pathlib import Path

    from server.kernel.plugins.packages import ResolvedPackage

__all__ = ["PassthroughSandboxProvider"]


class PassthroughSandboxProvider:
    """``SandboxProvider`` 的测试替身：``backend="passthrough"``，记下开过的每个沙盒。"""

    def __init__(self) -> None:
        """空记录。"""
        self.opened: list[SandboxHandle] = []
        self.trackers: list[ProcessTrackingExecutor] = []
        self.calls: list[tuple[Path, Path | None, tuple[Path, ...]]] = []

    async def open(self, package: ResolvedPackage, workspace: Path, *,
                   input_root: Path | None = None,
                   extra_readable_roots: tuple[Path, ...] = ()) -> SandboxHandle:
        """开一个不隔离的「沙盒」；像本机后端一样不接受只读挂载的输入目录。"""
        self.calls.append((workspace, input_root, extra_readable_roots))
        if input_root is not None:
            raise RuntimeUnavailableError("passthrough 不支持只读挂载输入")
        await asyncio.to_thread(workspace.mkdir, parents=True, exist_ok=True)
        tracking = ProcessTrackingExecutor(taifeng.LocalCommandExecutor())
        handle = SandboxHandle(executor=tracking, workspace=workspace,
                               workspace_inside=str(workspace), backend="passthrough",
                               closer=tracking.close,
                               filesystem=taifeng.LocalWorkspaceFS(workspace))
        self.opened.append(handle)
        self.trackers.append(tracking)
        return handle

    async def close_workspace(self, workspace: Path) -> None:
        """没有跨进程遗留的资源。"""

    async def open_connectors(self, package: ResolvedPackage, workspace: Path, *,
                              extra_readable_roots: tuple[Path, ...] = ()) -> SandboxHandle:
        """匠人不用连接器。"""
        raise RuntimeUnavailableError("passthrough 不开连接器沙盒")
