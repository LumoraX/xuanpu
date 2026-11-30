"""第一版配置段 ``v1.gate``：闸门与撤回（L6）：判定、等我定、留痕、撤回。"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class GateSection(LaneSection):
    """``v1.gate`` 段：每日清理的钟点与反向命令的超时。"""

    sweep_hour: int = Field(default=3, ge=0, le=23)
    """每天清理过期撤回快照与旧判定的钟点（主人当地时间）。"""
    undo_timeout_seconds: float = Field(default=30.0, gt=0)
    """撤回时派发反向命令的超时（秒）；超时记结果不明。"""


__all__ = ["GateSection"]
