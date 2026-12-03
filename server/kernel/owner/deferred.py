"""延迟取的依赖：内核自己的小件，不依赖组合根。

组合根把「用时才取得到」的端口包成 ``Deferred``（包一个零参可调用对象），主人线的服务在用到时
经 ``resolve`` 取出真对象；传现成对象时 ``resolve`` 原样交回。这样内核不必 import 组合根的类型。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


class Deferred[T]:
    """包一个零参可调用对象，``get()`` 时才调用它取依赖。"""

    def __init__(self, getter: Callable[[], T]) -> None:
        """记下取依赖的方法，不立即调用。"""
        self._getter = getter

    def get(self) -> T:
        """取依赖；取不到时由 ``getter`` 自己抛错。"""
        return self._getter()


def resolve[T](dep: Deferred[T] | T) -> T:
    """``Deferred`` 就现取，否则原样交回。"""
    if isinstance(dep, Deferred):
        return dep.get()
    return dep


__all__ = ["Deferred", "resolve"]
