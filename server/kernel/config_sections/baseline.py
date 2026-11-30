"""第一版配置段 ``v1.baseline``：底线修复（L14）：启动时的严格名单检查等。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class BaselineSection(LaneSection):
    """``v1.baseline`` 段：底线修复（L14）：启动时的严格名单检查等。"""


__all__ = ["BaselineSection"]
