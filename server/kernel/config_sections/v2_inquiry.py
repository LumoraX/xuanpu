"""第二版配置段 ``v2.inquiry``：查证（N4）。"""

from __future__ import annotations

from pydantic import field_validator

from server.kernel.config_sections.v2_base import V2Segment

MIN_WATCH_INTERVAL_HOURS = 24
"""「盯着」每条至多一天查一次（产品目标第 6 节、设计稿第 5.6 节第 7 条）。"""


class InquirySection(V2Segment):
    """``v2.inquiry`` 段：查证（N4）。

    Attributes:
        max_searches: 一次查证最多搜几次。
        max_reads: 一次查证最多读几个网页（抽取次数同此上限）。
        watch_min_interval_hours: 「盯着」最短多少小时查一次；只收 ≥ 24。
        butler_commands: 管家能调的领域命令。
        max_gap_per_day: 明摆着要查（``trigger=gap``）的查证每位主人每天至多几件。
        max_watches: 同时至多盯几条。
        watch_default_days: 「盯着」默认盯几天。
        watch_max_days: 「盯着」最长盯几天。
        check_timeout_seconds: 当轮快查的总时长上限。
        background_timeout_seconds: 「更多」里开的查证在后台跑的时长上限。
    """

    max_searches: int = 3
    max_reads: int = 5
    watch_min_interval_hours: int = 24
    butler_commands: tuple[str, ...] = ("inquiry.open",)
    max_gap_per_day: int = 5
    max_watches: int = 10
    watch_default_days: int = 30
    watch_max_days: int = 90
    check_timeout_seconds: float = 45
    background_timeout_seconds: float = 120

    @field_validator("watch_min_interval_hours")
    @classmethod
    def _at_least_a_day(cls, value: int) -> int:
        """间隔下限：不到 24 小时拒收（每条至多一天一次）。"""
        if value < MIN_WATCH_INTERVAL_HOURS:
            raise ValueError(f"watch_min_interval_hours 至少 {MIN_WATCH_INTERVAL_HOURS}")
        return value


__all__ = ["MIN_WATCH_INTERVAL_HOURS", "InquirySection"]
