"""第一版配置段 ``v1.events``：事件骨干与委托（L3）：分发器、SSE、概览与舞台。

字段都带默认值，数值都必须大于 0；写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from pydantic import Field

from server.kernel.config_sections._base import LaneSection


class EventsSection(LaneSection):
    """``v1.events`` 段：事件骨干与委托（L3）：分发器、SSE、概览与舞台。"""

    dispatcher_max_parallel: int = Field(default=16, gt=0)
    """分发器同时处理的（主人，处理器）对的上限。"""
    dispatcher_reconcile_seconds: float = Field(default=30.0, gt=0)
    """分发器兜底对账的间隔（秒）：补上丢失的提交提示。"""
    dispatcher_page_size: int = Field(default=200, gt=0)
    """分发器每次从日志读取的事件条数。"""
    scheduler_tick_seconds: float = Field(default=1.0, gt=0)
    """定时器与分发器工作者循环的最长睡眠（秒）。"""
    presence_grace_seconds: float = Field(default=60.0, gt=0)
    """页面断开后仍算在线的宽限（秒）。"""
    stream_idle_poll_seconds: float = Field(default=5.0, gt=0)
    """事件流空闲时兜底轮询的间隔（秒）。"""
    stream_gap_grace_seconds: float = Field(default=10.0, gt=0)
    """事件流遇到 seq 空洞时等它补上的宽限（秒）。"""
    stage_recent: int = Field(default=200, gt=0)
    """舞台不带游标时给的最近事件条数。"""
    overview_notifications_limit: int = Field(default=20, gt=0)
    """概览通知块的条数。"""


__all__ = ["EventsSection"]
