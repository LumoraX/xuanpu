"""第二版配置段 ``v2.inquiry``：查证（N4）。"""

from __future__ import annotations

from server.kernel.config_sections.v2_base import V2Segment


class InquirySection(V2Segment):
    """``v2.inquiry`` 段：查证（N4）。

    Attributes:
        max_searches: 一次查证最多搜几次。
        max_reads: 一次查证最多读几个网页。
        watch_min_interval_hours: 「盯着」最短多少小时查一次。
        butler_commands: 管家能调的领域命令。
    """

    max_searches: int = 3
    max_reads: int = 5
    watch_min_interval_hours: int = 24
    butler_commands: tuple[str, ...] = ("inquiry.open",)


__all__ = ["InquirySection"]
