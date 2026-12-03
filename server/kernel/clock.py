"""组合根的时钟端口 ``WallClock``：各组合模块取「现在」都经它。

生产里由组合模块 ``core`` 交出墙上时间（``server.kernel.events.clock.utc_now``）；测试与评测用
``compose_all(..., overrides={WallClock: ...})`` 换成可控的钟，让定时器与处理器看同一只钟。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import datetime

__all__ = ["WallClock"]


class WallClock(Protocol):
    """时钟：调用一次交回带时区的当前时间。"""

    def __call__(self) -> datetime:
        """带时区的当前时间。"""
        ...
