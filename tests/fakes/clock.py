"""假实现共用的时钟协议：``FakeClock``（可控）与 ``SystemClock``（真实时间）都满足。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol


class Clock(Protocol):
    """能报当前时间的时钟。"""

    @property
    def now(self) -> datetime:
        """当前时间（带时区）。"""
        ...


class SystemClock:
    """真实时钟：没注入 ``FakeClock`` 时用。"""

    @property
    def now(self) -> datetime:
        """当前 UTC 时间。"""
        return datetime.now(UTC)
