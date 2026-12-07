"""第三版配置段 ``v3.learning``：越用越懂与自己长本事（E2）。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections.v3_base import V3Segment


class LearningSection(V3Segment):
    """``v3.learning`` 段：越用越懂与自己长本事（E2）。

    Attributes:
        repeat_threshold: 同类事反复出现几次才算一个模式（≥ 2）。
        pattern_window_days: 在多少天的窗口里数重复（≥ 1）。
        max_proposals_per_week: 每周至多提议几项新本事（≥ 0）。
    """

    repeat_threshold: int = Field(default=3, ge=2)
    pattern_window_days: int = Field(default=14, ge=1)
    max_proposals_per_week: int = Field(default=2, ge=0)


__all__ = ["LearningSection"]
