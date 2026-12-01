"""委托的事件类型：导入本模块即登记。payload 只放引用与摘要，时间一律写进 payload。"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003  pydantic 需要运行期解析
from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type


@event_type("steward.CommissionOpened")
class CommissionOpened(BaseModel):
    """接下一件委托。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    brief: str
    source_message_id: str
    at: datetime


@event_type("steward.CommissionStepRecorded")
class CommissionStepRecorded(BaseModel):
    """委托往前走了一步。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    kind: Literal["dispatched", "progress", "accepted"]
    summary: str
    ref: str | None
    expect_by: datetime | None
    at: datetime


@event_type("steward.CommissionBlocked")
class CommissionBlocked(BaseModel):
    """委托卡住了。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    reason: str
    alternatives: list[str]
    needs_from_owner: str
    needs_owner: bool
    at: datetime


@event_type("steward.CommissionOverdue")
class CommissionOverdue(BaseModel):
    """委托超过了预期完成时间（只提醒，不改状态）。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    expect_by: datetime
    revision: int
    at: datetime


@event_type("steward.CommissionClosed")
class CommissionClosed(BaseModel):
    """委托收口；``summary`` 是 brief 截到 80 字。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    outcome: str
    summary: str
    at: datetime


@event_type("steward.CommissionReopened")
class CommissionReopened(BaseModel):
    """收口的委托在窗口内重开，回到收口前的状态。"""

    model_config = ConfigDict(extra="forbid")

    commission_id: str
    state: Literal["opened", "dispatched", "accepted", "blocked"]
    at: datetime
