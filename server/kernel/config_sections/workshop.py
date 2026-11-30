"""第一版配置段 ``v1.workshop``：匠人（L9）：文件、成果、并行与接力。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class WorkshopSection(LaneSection):
    """``v1.workshop`` 段：匠人（L9）：文件、成果、并行与接力。"""


__all__ = ["WorkshopSection"]
