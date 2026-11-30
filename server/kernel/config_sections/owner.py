"""第一版配置段 ``v1.owner``：主人与账号（L1）：注册、登录、导出与注销。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class OwnerSection(LaneSection):
    """``v1.owner`` 段：主人与账号（L1）：注册、登录、导出与注销。"""


__all__ = ["OwnerSection"]
