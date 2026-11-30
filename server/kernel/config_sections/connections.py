"""第一版配置段 ``v1.connections``：连接（L5）：飞书、Google 等外部来源。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class ConnectionsSection(LaneSection):
    """``v1.connections`` 段：连接（L5）：飞书、Google 等外部来源。"""


__all__ = ["ConnectionsSection"]
