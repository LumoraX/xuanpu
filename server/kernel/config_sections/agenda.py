"""第一版配置段 ``v1.agenda``：事务（L4）：待办、日程、提醒。

每个字段都带默认值（设计稿钉死的值），并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class AgendaSection(LaneSection):
    """``v1.agenda`` 段：事务（L4）：待办、日程、提醒。

    Attributes:
        tight_gap_minutes: 撞车检测的过紧阈值（分钟）：两条日程间隔小于它算过紧，0 表示不报过紧。
        source_write_timeout_seconds: 写正本（外部日历、待办来源）最多等几秒，超时算写不进去。
        source_read_timeout_seconds: 读一个来源最多等几秒，超时这一家记为这次没读到。
    """

    tight_gap_minutes: int = Field(default=30, ge=0, le=1440)
    source_write_timeout_seconds: float = Field(default=10.0, gt=0, le=120)
    source_read_timeout_seconds: float = Field(default=3.0, gt=0, le=60)


__all__ = ["AgendaSection"]
