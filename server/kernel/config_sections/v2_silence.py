"""第二版配置段 ``v2.silence``：久不回（N3）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v2_base import V2Segment


class SilenceSection(V2Segment):
    """``v2.silence`` 段：久不回（N3）。等到 ``min(default_hours, 期限 − deadline_margin_hours)``。

    Attributes:
        default_hours: 默认等主人多少小时（1–168）。
        deadline_margin_hours: 离期限至少留多少小时。
        remind_before_hours: 到点前多少小时再提醒一次。
        min_wait_minutes: 能等的时间短于它就不等（不许久不回自己办）。
    """

    default_hours: int = Field(default=24, ge=1, le=168)
    deadline_margin_hours: int = 2
    remind_before_hours: int = 2
    min_wait_minutes: int = 30


__all__ = ["SilenceSection"]
