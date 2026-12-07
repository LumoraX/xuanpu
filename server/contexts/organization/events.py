"""组织上下文的事件类型（W4-0 契约稿第 9.2 节）：导入本模块即登记，O2 发出。

载荷只放引用、名字与状态，不放交办原文；每个模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.organization.api import (  # noqa: TC001 —— pydantic 运行时要解析注解
    AssignmentState,
    SeatHolderKind,
)
from server.kernel.events.registry import event_type


@event_type("organization.OrganizationCreated")
class OrganizationCreated(BaseModel):
    """一位个人主人新建了组织玄圃（成为唯一管理员）。"""

    model_config = ConfigDict(extra="forbid")

    org_owner_id: str
    creator_owner_id: str
    display_name: str = Field(max_length=200)


class _SeatChange(BaseModel):
    """席位事件的共同载荷。"""

    model_config = ConfigDict(extra="forbid")

    seat_id: str
    name: str = Field(max_length=200)
    holder_kind: SeatHolderKind


@event_type("organization.SeatUpserted")
class SeatUpserted(_SeatChange):
    """新建或改了一个席位。"""


@event_type("organization.SeatHandedOver")
class SeatHandedOver(_SeatChange):
    """席位换了负责方。"""


class _GoalChange(BaseModel):
    """目标事件的共同载荷。"""

    model_config = ConfigDict(extra="forbid")

    goal_id: str
    title: str = Field(max_length=120)
    priority: int = Field(ge=1, le=5)


@event_type("organization.GoalSet")
class GoalSet(_GoalChange):
    """新建或改了一条组织目标。"""


@event_type("organization.GoalRetired")
class GoalRetired(_GoalChange):
    """停用了一条组织目标。"""


class _AssignmentChange(BaseModel):
    """交办事件的共同载荷。"""

    model_config = ConfigDict(extra="forbid")

    assignment_id: str
    seat_id: str
    state: AssignmentState


@event_type("organization.AssignmentDispatched")
class AssignmentDispatched(_AssignmentChange):
    """派了一件交办到席位。"""


@event_type("organization.AssignmentUpdated")
class AssignmentUpdated(_AssignmentChange):
    """交办的状态变了（接、推、改期、交草稿……）。"""


@event_type("organization.AssignmentAccepted")
class AssignmentAccepted(_AssignmentChange):
    """组织验收了席位交来的成果。"""


__all__ = [
    "AssignmentAccepted", "AssignmentDispatched", "AssignmentUpdated", "GoalRetired", "GoalSet",
    "OrganizationCreated", "SeatHandedOver", "SeatUpserted",
]
