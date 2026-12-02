"""第一版配置段 ``v1.steward``：管家（L8）：对话、魂、委托与晨报。

每个字段都带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class StewardSection(LaneSection):
    """``v1.steward`` 段：管家（L8）：对话、魂、委托与晨报。"""

    ack_window_seconds: float = Field(default=3.0, gt=0, le=5.0)
    """收到话后必须在这个时间内给出回执（产品目标：不超过 5 秒）。"""
    max_surfaced: int = Field(default=3, ge=1, le=3)
    """一次禀报最多浮出几件事。"""
    stall_days: int = Field(default=3, ge=1)
    """事情几天没动静算停滞。"""
    nudge_cooldown_days: int = Field(default=7, ge=1)
    """同一件事两次提醒之间至少隔几天。"""
    surface_dedupe_hours: int = Field(default=24, ge=1)
    """同一件事多少小时内不重复浮出。"""
    onboarding_days: int = Field(default=3, ge=0)
    """新主人头几天走上手引导。"""
    max_rounds: int = Field(default=6, ge=2, le=20)
    """一轮管家最多几次「想一步、做一步」。"""
    model_tier: Literal["fast", "balanced", "deep"] = "balanced"
    """管家对话用的模型档位。"""
    history_page_max: int = Field(default=200, ge=1, le=1000)
    """历史消息一页最多返回几条。"""
    butler_commands: tuple[str, ...] = (
        "agenda.create_todo", "agenda.update_todo", "agenda.complete_todo",
        "agenda.create_event", "agenda.update_event", "agenda.set_reminder",
        "agenda.create_matter", "agenda.record_commitment",
        "steward.set_butler_name", "steward.set_outward_name",
    )
    """管家在对话里可以直接调用的命令名单。"""


__all__ = ["StewardSection"]
