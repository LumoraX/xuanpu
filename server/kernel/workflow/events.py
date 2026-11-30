"""工作流的事件类型：导入本模块即登记。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("workflow.TimerFired")
class TimerFired(BaseModel):
    """一个定时到点：带原 key、topic、载荷，以及实际触发比约定晚了几秒。"""

    model_config = ConfigDict(extra="forbid")

    key: str
    topic: str
    payload: dict[str, Any]
    late_by_seconds: float
