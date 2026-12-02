"""组合模块共用的取钟法：经组合根的 ``WallClock`` 端口取「现在」。

文件名以 ``_`` 开头，所以不会被 ``compose_all`` 当成组合模块调用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.clock import WallClock

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.composition import Composer

__all__ = ["clock_of"]


def clock_of(composer: Composer) -> Callable[[], datetime]:
    """声明要用 ``WallClock``，交回一个每次调用都转给它的取时函数。

    组合时就能交给各实现的构造函数；真正取钟要等 ``compose_all`` 收尾之后（第一次调用时）。
    """
    port = composer.require(WallClock)

    def now() -> datetime:
        """组合根时钟的当前时间。"""
        return port.get()()

    return now
