"""控制面后端登记表：后端名 → 打开函数（规范第 10 节）。

``server.bootstrap`` 按 ``control_plane.backend`` 查这张表打开控制面存储与身份存储。本包里每个
公开模块（不以 ``_`` 开头）在导入时调 ``register_control_plane_backend`` 登记一个后端；第一次查表时
按文件名顺序导入全部模块。W0b 登记 ``memory`` 与 ``postgres``；单人存储线（L2）加 ``sqlite.py``，
不改 ``bootstrap.py`` 与本文件。
"""

from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

from server.kernel.errors import ConfigError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.kernel.config import ServerConfig
    from server.kernel.owner.identity import IdentityStore
    from server.kernel.storage.controlplane.store import ControlPlaneStore


async def _nothing_to_close() -> None:
    """内存后端没有要释放的资源。"""


@dataclass(frozen=True)
class Stores:
    """一个后端打开出来的存储：控制面与身份存储同一后端。

    Attributes:
        control: 控制面存储。
        identity: 身份存储。
        close: 释放连接池等资源；平台退出时调一次。
    """

    control: ControlPlaneStore
    identity: IdentityStore
    close: Callable[[], Awaitable[None]] = _nothing_to_close


_OPENERS: dict[str, Callable[[ServerConfig], Awaitable[Stores]]] = {}
_discovered = False


def register_control_plane_backend(
    name: str, opener: Callable[[ServerConfig], Awaitable[Stores]]
) -> None:
    """登记一个控制面后端；同名登记两次抛 ``ValueError``。"""
    if name in _OPENERS:
        raise ValueError(f"控制面后端 {name!r} 已经登记过")
    _OPENERS[name] = opener


def _discover() -> None:
    """按文件名顺序导入本包的公开模块，让它们登记自己；只做一次。"""
    global _discovered  # noqa: PLW0603 —— 进程级登记表，只发现一次
    if _discovered:
        return
    _discovered = True
    for module in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        if not module.name.startswith("_"):
            importlib.import_module(f"{__name__}.{module.name}")


def registered_backends() -> tuple[str, ...]:
    """已登记的后端名，按名字排序。"""
    _discover()
    return tuple(sorted(_OPENERS))


def opener_for(name: str) -> Callable[[ServerConfig], Awaitable[Stores]]:
    """查后端名对应的打开函数；没登记抛 ``ConfigError``，说出已登记的后端。"""
    _discover()
    opener = _OPENERS.get(name)
    if opener is None:
        raise ConfigError(
            f"控制面后端 {name!r} 没有登记打开函数；已登记的有：{', '.join(sorted(_OPENERS))}")
    return opener


__all__ = ["Stores", "opener_for", "register_control_plane_backend", "registered_backends"]
