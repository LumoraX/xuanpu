"""第一版配置段 ``v1.agenda``：事务（L4）：待办、日程、提醒。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class AgendaSection(LaneSection):
    """``v1.agenda`` 段：事务（L4）：待办、日程、提醒。"""


__all__ = ["AgendaSection"]
