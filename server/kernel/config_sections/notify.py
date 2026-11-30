"""第一版配置段 ``v1.notify``：通知（L11）：投递、静默时段与每日次数。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class NotifySection(LaneSection):
    """``v1.notify`` 段：通知（L11）：投递、静默时段与每日次数。"""


__all__ = ["NotifySection"]
