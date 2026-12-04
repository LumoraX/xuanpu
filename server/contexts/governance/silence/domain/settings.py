"""主人的久不回设置（设计稿第 5.8 节）：开关与等几小时；改了只影响之后的事。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— dataclass 字段注解

MIN_HOURS = 1
MAX_HOURS = 168


@dataclass(frozen=True)
class SilenceSettings:
    """一位主人的久不回设置。

    Attributes:
        enabled: 久不回自己判断开没开（关着时新的事一直等主人定）。
        hours: 默认等多少小时（1–168）。
        updated_at: 最近一次改的时刻；从没改过为 None。
    """

    enabled: bool = True
    hours: int = 24
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        """时长只许 1–168 小时。

        Raises:
            ValueError: 时长越界。
        """
        if not MIN_HOURS <= self.hours <= MAX_HOURS:
            raise ValueError(f"久不回的时长要在 {MIN_HOURS}–{MAX_HOURS} 小时之间")


__all__ = ["MAX_HOURS", "MIN_HOURS", "SilenceSettings"]
