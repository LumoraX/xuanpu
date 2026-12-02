"""按键（如客户端 IP）的滑动窗口限速：注册与找回口令接口用，超了报 ``429``。

只在本进程内存里计数：多实例部署时每个实例各算各的，上限按实例数放大；第一版单实例够用。
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING

from server.kernel.errors import PlatformError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime, timedelta

SIGNUPS_PER_IP_PER_HOUR = 10
"""同一 IP 每小时至多注册几次。"""
FORGOT_PER_IP_PER_HOUR = 10
"""同一 IP 每小时至多发几次「忘记口令」。"""
FORGOT_PER_EMAIL_PER_HOUR = 3
"""同一邮箱每小时至多收几封找回信（防被人拿来轰炸邮箱）。"""


class SignupThrottled(PlatformError):
    """注册太频繁。"""

    code = "rate_limited"
    status = 429


class SlidingWindowLimit:
    """滑动窗口限速：同一个键在 ``window`` 内至多 ``limit`` 次。"""

    def __init__(self, limit: int, window: timedelta,
                 clock: Callable[[], datetime]) -> None:
        """上限、窗口与时钟（注入，测试不用真实时间）。

        Raises:
            ValueError: 上限不是正数或窗口不是正时长。
        """
        if limit <= 0 or window.total_seconds() <= 0:
            raise ValueError("限速的上限与窗口都要是正数")
        self._limit = limit
        self._window = window
        self._clock = clock
        self._hits: dict[str, deque[datetime]] = {}

    def hit(self, key: str) -> None:
        """记一次；窗口里已满 ``limit`` 次则抛 ``SignupThrottled``（这次不计入）。"""
        now = self._clock()
        self._prune(now)
        hits = self._hits.setdefault(key, deque())
        if len(hits) >= self._limit:
            raise SignupThrottled("注册太频繁，请稍后再试")
        hits.append(now)

    def _prune(self, now: datetime) -> None:
        """丢掉所有键里出了窗口的记录；空了的键整个删掉，免得内存只涨不落。"""
        cutoff = now - self._window
        for key in list(self._hits):
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                del self._hits[key]


__all__ = ["FORGOT_PER_EMAIL_PER_HOUR", "FORGOT_PER_IP_PER_HOUR", "SIGNUPS_PER_IP_PER_HOUR", "SignupThrottled", "SlidingWindowLimit"]
