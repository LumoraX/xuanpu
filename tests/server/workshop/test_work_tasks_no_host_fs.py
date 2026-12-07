"""底线 #9 回归测试：``office_tools`` 绝不暴露基于宿主 ``LocalWorkspaceFS`` 的读写文件工具。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import taifeng

from server.contexts.workshop.work_tasks.tools import office_tools
from server.kernel.gate.approval import build_policy
from server.kernel.runtime.sandbox import SandboxHandle

if TYPE_CHECKING:
    from pathlib import Path


class _DummyExecutor:
    """占位执行器（构造工具规格不启动进程）。"""

    async def start(self, spec: taifeng.CommandSpec) -> Any:
        raise AssertionError(f"本测不启动进程：{spec}")


class _FakeRemoteSandboxFS:
    """模拟 Docker 容器守护进程侧的非宿主 ``WorkspaceFS``（满足协议但不触碰宿主文件系统）。"""

    @property
    def root(self) -> str:
        """返回容器内工作区根路径。"""
        return "/workspace"

    def resolve(self, path: str) -> str:
        """规范化容器内路径。"""
        return f"/workspace/{path.lstrip('/')}"

    async def read_bytes(self, path: str) -> bytes:
        """占位读文件。"""
        raise FileNotFoundError(path)

    async def write_bytes(self, path: str, data: bytes, *, create_parents: bool = True) -> None:
        """占位写文件。"""
        del path, data, create_parents

    async def metadata(self, path: str) -> Any:
        """占位元数据查询。"""
        raise NotImplementedError(path)

    async def list_directory(self, path: str) -> list[Any]:
        """占位列目录。"""
        raise NotImplementedError(path)

    async def remove(self, path: str, *, recursive: bool = False) -> None:
        """占位删除。"""
        raise NotImplementedError(f"{path}:{recursive}")


def test_office_tools_rejects_local_workspace_fs_on_local_backend(tmp_path: Path) -> None:
    """本机沙盒下 ``office_tools`` 只交回 ``shell_exec``，绝不暴露宿主文件工具。"""
    handle = SandboxHandle(
        executor=_DummyExecutor(),
        workspace=tmp_path,
        workspace_inside=str(tmp_path),
        backend="local",
        filesystem=taifeng.LocalWorkspaceFS(tmp_path),
    )
    policy = build_policy("relaxed", workspace_root=handle.workspace_inside)
    names = {tool.name for tool in office_tools(handle, policy)}
    assert names == {"shell_exec"}
    assert not names & {"file_read", "file_write", "file_edit", "list_dir", "glob", "grep"}


def test_office_tools_rejects_local_workspace_fs_even_on_non_local_backend(tmp_path: Path) -> None:
    """即使后端名称不是 ``local``，只要传入 ``LocalWorkspaceFS`` 仍拒绝暴露宿主文件工具。"""
    handle = SandboxHandle(
        executor=_DummyExecutor(),
        workspace=tmp_path,
        workspace_inside="/workspace",
        backend="docker",
        filesystem=taifeng.LocalWorkspaceFS(tmp_path),
    )
    policy = build_policy("relaxed", workspace_root=handle.workspace_inside)
    names = {tool.name for tool in office_tools(handle, policy)}
    assert names == {"shell_exec"}


def test_office_tools_allows_remote_container_daemon_fs(tmp_path: Path) -> None:
    """容器守护进程侧的非宿主 ``WorkspaceFS`` 允许在容器内提供 ``file_read``/``file_write``。"""
    handle = SandboxHandle(
        executor=_DummyExecutor(),
        workspace=tmp_path,
        workspace_inside="/workspace",
        backend="docker",
        filesystem=_FakeRemoteSandboxFS(),
    )
    policy = build_policy("standard", workspace_root=handle.workspace_inside)
    names = {tool.name for tool in office_tools(handle, policy)}
    assert names == {"file_read", "file_write", "shell_exec"}
