"""第二版配置段 ``v2.grants``：长期授权（N2）。"""

from __future__ import annotations

from server.kernel.config_sections.v2_base import V2Segment


class GrantsSection(V2Segment):
    """``v2.grants`` 段：长期授权（N2）。授权必写到期（总设计稿第 8 节第 4 问）。

    Attributes:
        default_days: 主人没写到期时默认多少天。
        max_days: 到期最长多少天。
        expiry_notice_days: 到期前多少天提醒主人。
    """

    default_days: int = 90
    max_days: int = 365
    expiry_notice_days: int = 7


__all__ = ["GrantsSection"]
