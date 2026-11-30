"""控制面后端 ``memory``：只用于试用，进程退出即丢失。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.storage.controlplane.backends import Stores, register_control_plane_backend
from server.kernel.storage.controlplane.memory import InMemoryControlPlane

if TYPE_CHECKING:
    from server.kernel.config import ServerConfig


async def open_memory(config: ServerConfig) -> Stores:
    """内存控制面；身份存储以它为准判断租户是否存在。"""
    del config  # 内存后端不需要任何配置
    control = InMemoryControlPlane()
    return Stores(control=control, identity=InMemoryIdentityStore(control))


register_control_plane_backend("memory", open_memory)

__all__ = ["open_memory"]
