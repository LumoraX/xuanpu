"""事务发布的事件类型：导入本模块即登记（``compose_all`` 会导入全部 ``events.py``）。

payload 只放标识、标题摘要（≤ 80 字，用 ``summary_of`` 截断）、UTC ISO 时间与 ``source_id``，
不放描述、参与人等正文；要细节的一方凭标识经 ``AgendaApi`` 或命令总线的查询去读。每个模型都
``extra="forbid"``，多出字段在 ``append`` 时就报错、整个事务回滚。

设计稿第 4 节以外多出的 ``ReminderUpdated``、``CommitmentUpdated``、``CommitmentDeleted``、
``InvitationDiscarded`` 是加法。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type

if TYPE_CHECKING:
    from server.contexts.agenda.api import Conflict

SUMMARY_MAX = 80
"""事件里标题摘要的最大字数。"""

Summary = Annotated[str, Field(max_length=SUMMARY_MAX)]
"""标题摘要：最多 80 字，由 ``summary_of`` 截断得到。"""

ItemKind = Literal["todo", "event", "reminder", "matter", "commitment", "invitation"]
"""可以恢复的条目种类。"""

SyncKind = Literal["todo", "event"]
"""有正本、会写不进去等重试的条目种类。"""

Direction = Literal["owner_promised", "promised_to_owner"]
"""承诺的方向：主人答应别人的，或别人答应主人的。"""


def summary_of(title: str) -> str:
    """标题摘要：不超过 80 字原样返回，超了截到 79 字加「…」。"""
    if len(title) <= SUMMARY_MAX:
        return title
    return title[:SUMMARY_MAX - 1] + "…"


class _Payload(BaseModel):
    """事件 payload 的基类：多出字段一律不合模型。"""

    model_config = ConfigDict(extra="forbid")


class ConflictRef(_Payload):
    """事件里带的一处撞车：与 ``AgendaApi`` 的 ``Conflict`` 同形。"""

    kind: Literal["overlap", "tight"]
    first_ref: str
    second_ref: str
    gap_minutes: int | None

    @classmethod
    def of(cls, conflict: Conflict) -> ConflictRef:
        """由领域层算出的 ``Conflict`` 转成事件里的形状。"""
        return cls(kind=conflict.kind, first_ref=conflict.first_ref,
                   second_ref=conflict.second_ref, gap_minutes=conflict.gap_minutes)


# ---- 待办 ----


class _TodoPayload(_Payload):
    """待办事件的共同字段。"""

    todo_id: str
    title: Summary
    due_at: str | None
    source_id: str | None


@event_type("agenda.TodoCreated")
class TodoCreated(_TodoPayload):
    """新建了一条待办（本地或写进了正本）。"""


@event_type("agenda.TodoUpdated")
class TodoUpdated(_TodoPayload):
    """改了一条待办。"""


@event_type("agenda.TodoCompleted")
class TodoCompleted(_TodoPayload):
    """一条待办做完了。"""


@event_type("agenda.TodoReopened")
class TodoReopened(_TodoPayload):
    """一条做完的待办重新打开。"""


@event_type("agenda.TodoDeleted")
class TodoDeleted(_TodoPayload):
    """删了一条待办（30 天内可经撤回恢复）。"""


# ---- 日程 ----


class _EventPayload(_Payload):
    """日程排定与改动的共同字段：带这次发现的撞车。"""

    event_id: str
    title: Summary
    start: str
    end: str
    source_id: str | None
    conflicts: list[ConflictRef]


@event_type("agenda.EventScheduled")
class EventScheduled(_EventPayload):
    """排了一条日程。"""


@event_type("agenda.EventUpdated")
class EventUpdated(_EventPayload):
    """改了一条日程。"""


@event_type("agenda.EventCancelled")
class EventCancelled(_Payload):
    """取消（删）了一条日程。"""

    event_id: str
    title: Summary
    source_id: str | None


# ---- 提醒 ----


class _ReminderPayload(_Payload):
    """提醒设定与改动的共同字段。"""

    reminder_id: str
    title: Summary
    due_at: str


@event_type("agenda.ReminderSet")
class ReminderSet(_ReminderPayload):
    """设了一条提醒。"""


@event_type("agenda.ReminderUpdated")
class ReminderUpdated(_ReminderPayload):
    """改了一条提醒。"""


@event_type("agenda.ReminderCancelled")
class ReminderCancelled(_Payload):
    """取消了一条提醒。"""

    reminder_id: str


@event_type("agenda.ReminderFired")
class ReminderFired(_ReminderPayload):
    """一条提醒到点发出；``late_by_seconds`` 是比约定晚了几秒。"""

    late_by_seconds: float


# ---- 事项 ----


@event_type("agenda.MatterChanged")
class MatterChanged(_Payload):
    """事项新建、改动、归档、恢复或删除。"""

    matter_id: str
    title: Summary
    status: Literal["active", "completed", "archived"]
    change: Literal["created", "updated", "archived", "restored", "deleted"]


# ---- 承诺 ----


class _CommitmentPayload(_Payload):
    """承诺记下与改动的共同字段。"""

    commitment_id: str
    direction: Direction
    due_at: str
    matter_id: str | None


@event_type("agenda.CommitmentRecorded")
class CommitmentRecorded(_CommitmentPayload):
    """记下了一件承诺。"""


@event_type("agenda.CommitmentUpdated")
class CommitmentUpdated(_CommitmentPayload):
    """改了一件承诺。"""


@event_type("agenda.CommitmentDue")
class CommitmentDue(_Payload):
    """一件承诺快到期（``before``，主人答应的才有）或到期（``due``）。"""

    commitment_id: str
    direction: Direction
    due_at: str
    phase: Literal["before", "due"]


@event_type("agenda.CommitmentClosed")
class CommitmentClosed(_Payload):
    """一件承诺了结：兑现或放下。"""

    commitment_id: str
    status: Literal["kept", "dropped"]


@event_type("agenda.CommitmentDeleted")
class CommitmentDeleted(_Payload):
    """删了一件承诺（撤回「记下承诺」时）。"""

    commitment_id: str


# ---- 邀请草稿 ----


@event_type("agenda.InvitationDrafted")
class InvitationDrafted(_Payload):
    """起草了一份邀请（只起草，发不发由主人自己）。"""

    invitation_id: str
    hold_event_ref: str | None
    start: str
    end: str


@event_type("agenda.InvitationDiscarded")
class InvitationDiscarded(_Payload):
    """丢弃了一份邀请草稿。"""

    invitation_id: str


# ---- 同步与恢复 ----


@event_type("agenda.SyncFailed")
class SyncFailed(_Payload):
    """写正本没写进去，先存在本地等重试；``attempts`` 是已经失败的次数。"""

    item_id: str
    kind: SyncKind
    source_id: str
    attempts: int
    error_code: str


@event_type("agenda.SyncRecovered")
class SyncRecovered(_Payload):
    """重试写进了正本：本地那份换成外部引用 ``external_ref``。"""

    item_id: str
    kind: SyncKind
    source_id: str
    external_ref: str


@event_type("agenda.ItemRestored")
class ItemRestored(_Payload):
    """撤回删除：一条条目按快照恢复。"""

    kind: ItemKind
    item_id: str


EVENT_TYPES: dict[str, type[BaseModel]] = {
    "agenda.TodoCreated": TodoCreated,
    "agenda.TodoUpdated": TodoUpdated,
    "agenda.TodoCompleted": TodoCompleted,
    "agenda.TodoReopened": TodoReopened,
    "agenda.TodoDeleted": TodoDeleted,
    "agenda.EventScheduled": EventScheduled,
    "agenda.EventUpdated": EventUpdated,
    "agenda.EventCancelled": EventCancelled,
    "agenda.ReminderSet": ReminderSet,
    "agenda.ReminderUpdated": ReminderUpdated,
    "agenda.ReminderCancelled": ReminderCancelled,
    "agenda.ReminderFired": ReminderFired,
    "agenda.MatterChanged": MatterChanged,
    "agenda.CommitmentRecorded": CommitmentRecorded,
    "agenda.CommitmentUpdated": CommitmentUpdated,
    "agenda.CommitmentDue": CommitmentDue,
    "agenda.CommitmentClosed": CommitmentClosed,
    "agenda.CommitmentDeleted": CommitmentDeleted,
    "agenda.InvitationDrafted": InvitationDrafted,
    "agenda.InvitationDiscarded": InvitationDiscarded,
    "agenda.SyncFailed": SyncFailed,
    "agenda.SyncRecovered": SyncRecovered,
    "agenda.ItemRestored": ItemRestored,
}
"""事务的全部事件：名字 → 模型（与 ``@event_type`` 登记的一致，测试逐条核对）。"""


__all__ = [
    "EVENT_TYPES",
    "SUMMARY_MAX",
    "CommitmentClosed",
    "CommitmentDeleted",
    "CommitmentDue",
    "CommitmentRecorded",
    "CommitmentUpdated",
    "ConflictRef",
    "Direction",
    "EventCancelled",
    "EventScheduled",
    "EventUpdated",
    "InvitationDiscarded",
    "InvitationDrafted",
    "ItemKind",
    "ItemRestored",
    "MatterChanged",
    "ReminderCancelled",
    "ReminderFired",
    "ReminderSet",
    "ReminderUpdated",
    "Summary",
    "SyncFailed",
    "SyncKind",
    "SyncRecovered",
    "TodoCompleted",
    "TodoCreated",
    "TodoDeleted",
    "TodoReopened",
    "TodoUpdated",
    "summary_of",
]
