"""第一版配置段 ``v1.gate``：闸门与撤回（L6）：判定、等我定、留痕、撤回。

W0b 只建空段落；字段由这条线自己加，每个字段都要带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from server.kernel.config_sections._base import LaneSection


class GateSection(LaneSection):
    """``v1.gate`` 段：闸门与撤回（L6）：判定、等我定、留痕、撤回。"""


__all__ = ["GateSection"]
