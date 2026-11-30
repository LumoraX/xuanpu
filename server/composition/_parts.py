"""组合根的零件：延迟取端口、异步资源登记、错误类型。

文件名以 ``_`` 开头，所以不会被 ``compose_all`` 当成组合模块调用。
"""

from __future__ import annotations

from collections.abc import Callable  # noqa: TC003 —— dataclass 字段标注
from contextlib import AbstractAsyncContextManager  # noqa: TC003 —— dataclass 字段标注
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.config import ServerConfig

__all__ = ["Lazy", "MissingPort", "PortNotReady", "Resource"]


class MissingPort(RuntimeError):  # noqa: N818 —— 名字由规范定
    """有端口被 ``require`` 了却没人 ``provide``：启动失败。

    Attributes:
        missing: 缺的端口类型，按名字排序。
    """

    def __init__(self, missing: Sequence[type[Any]]) -> None:
        """记下缺的端口，错误信息里逐个说出名字。"""
        self.missing = tuple(sorted(missing, key=lambda t: t.__name__))
        names = "、".join(t.__name__ for t in self.missing)
        super().__init__(f"组合根缺少端口的实现：{names}")


class PortNotReady(RuntimeError):  # noqa: N818 —— 与 MissingPort 同一套命名
    """端口还取不到：``compose_all`` 还没收尾，或它由异步资源提供而资源还没打开（或已关掉）。"""


@dataclass(frozen=True)
class Resource:
    """一项异步资源：应用启动时按登记顺序打开，停机时倒序关掉。

    Attributes:
        name: 资源名，组合根内唯一。
        factory: 拿完整配置造一个异步上下文管理器，进入时交出资源。
        provides: 给了就把进入时交出的值作为这个端口的实现。
    """

    name: str
    factory: Callable[[ServerConfig], AbstractAsyncContextManager[Any]]
    provides: type[Any] | None


class _Resolver:
    """``Lazy`` 要的那一点组合根能力（避免与 ``Composer`` 循环引用）。"""

    def resolve(self, port_type: type[Any]) -> object:
        """取已就绪的端口实现；没就绪抛 ``PortNotReady``。"""
        raise NotImplementedError


class Lazy[T]:
    """延迟取的端口：``require`` 交回它，处理函数、``on_ready`` 与工作者里再 ``get()``。

    这样组合模块不必在意文件名顺序：先调的线也能拿到后调的线（或异步资源）交出的实现。
    端口常是 ``Protocol``，mypy 不许把它当 ``type[T]`` 传，所以 ``require`` 交回 ``Lazy[Any]``，
    调用方给变量写上标注：``storage: Lazy[Storage] = composer.require(Storage)``。
    """

    def __init__(self, resolver: _Resolver, port_type: type[Any]) -> None:
        """记下从哪个组合根取哪个端口。"""
        self._resolver = resolver
        self.port_type = port_type

    def get(self) -> T:
        """取实现；``compose_all`` 收尾前、或资源还没打开时抛 ``PortNotReady``。"""
        return cast("T", self._resolver.resolve(self.port_type))
