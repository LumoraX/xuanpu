"""第一版配置段 ``v1.memory``：记忆（L7）：记什么、怎么检索、怎么忘。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class MemorySection(LaneSection):
    """``v1.memory`` 段：记忆（L7）：记什么、怎么检索、怎么忘。"""


__all__ = ["MemorySection"]
