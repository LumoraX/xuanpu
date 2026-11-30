"""第一版配置段 ``v1.usage``：模型与用量（L10）：密钥、计量与上限。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class UsageSection(LaneSection):
    """``v1.usage`` 段：模型与用量（L10）：密钥、计量与上限。"""


__all__ = ["UsageSection"]
