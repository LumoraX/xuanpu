"""第一版配置段 ``v1.selfhost``：单人存储与部署（L2）：SQLite 后端、本机开通与找回。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class SelfhostSection(LaneSection):
    """``v1.selfhost`` 段：单人存储与部署（L2）：SQLite 后端、本机开通与找回。"""


__all__ = ["SelfhostSection"]
