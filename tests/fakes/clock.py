"""假实现共用的时钟协议：``tests.fakes.scheduler.FakeClock`` 满足它。

假实现的时钟一律必须注入：不偷偷用真实时间，测试结果不随跑的钟点变。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from datetime import datetime


class Clock(Protocol):
    """能报当前时间的时钟。"""

    @property
    def now(self) -> datetime:
        """当前时间（带时区）。"""
        ...
