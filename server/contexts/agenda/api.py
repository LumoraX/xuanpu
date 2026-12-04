"""事务上下文（待办、日程、提醒）的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal, Protocol

# 旧工作台「管家整理」的值类型与辅助函数（#19/#20 加）：放在本上下文的 workspace 下，
# 经这里对外，让旧管家等别的上下文只走 api.py，不直接 import 事务内部模块。
from server.contexts.agenda.workspace.delivery_models import (
    DELIVERY_MAX_REPORT as DELIVERY_MAX_REPORT,
)
from server.contexts.agenda.workspace.delivery_models import (
    DELIVERY_MAX_SOURCE_TEXT as DELIVERY_MAX_SOURCE_TEXT,
)
from server.contexts.agenda.workspace.delivery_models import (
    DELIVERY_ROUTE_PREFIX as DELIVERY_ROUTE_PREFIX,
)
from server.contexts.agenda.workspace.delivery_models import DeliveryId as DeliveryId
from server.contexts.agenda.workspace.delivery_models import (
    DeliveryRequest as DeliveryRequest,
)
from server.contexts.agenda.workspace.delivery_models import (
    delivery_receipt as delivery_receipt,
)
from server.contexts.agenda.workspace.delivery_models import (
    delivery_route_input as delivery_route_input,
)
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date, datetime

    from server.kernel.gate.ports import Origin
    from server.kernel.scope import Label, Scope


class Unset:
    """「没给」的哨兵类型：更新时参数是它表示保持不变；传 None 才是清空。"""

    _instance: Unset | None = None

    def __new__(cls) -> Unset:
        """全进程只有一个实例。"""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        """调试时显示 UNSET。"""
        return "UNSET"


UNSET: Final = Unset()
"""更新类方法的参数默认值：表示这个字段不动。"""


@dataclass(frozen=True)
class Todo:
    """一条待办；``label`` 是存着的标签（第 2 波 I1 加，没交回为 None）。"""

    id: str
    title: str
    due: datetime | None
    status: Literal["open", "done"]
    matter_id: str | None
    source: str
    label: Label | None = None


@dataclass(frozen=True)
class CalendarEvent:
    """一条日程；``label`` 是存着的标签（外部日程取来源条目的标签；第 2 波 I1 加，没交回为 None）。"""

    id: str
    title: str
    start: datetime
    end: datetime
    attendees: tuple[str, ...]
    source: str
    label: Label | None = None
    busy: bool = True
    """忙闲：外部日程取来源的（主人标为空闲的为 False），本地日程恒为 True（第 3 波加法，契约稿第 5 节）。"""


@dataclass(frozen=True)
class Reminder:
    """一条提醒。"""

    id: str
    at: datetime
    text: str
    matter_id: str | None
    status: Literal["scheduled", "fired", "cancelled"]


@dataclass(frozen=True)
class CommitmentDue:
    """一件到期的承诺；``label`` 是存着的标签（第 2 波 I1 加，没交回为 None）。"""

    id: str
    title: str
    due_at: datetime
    counterparty: str | None
    label: Label | None = None


@dataclass(frozen=True)
class Conflict:
    """两条日程之间的冲突：重叠，或间隔太紧（``gap_minutes`` 为间隔，重叠时为 None）。"""

    kind: Literal["overlap", "tight"]
    first_ref: str
    second_ref: str
    gap_minutes: int | None


@dataclass(frozen=True)
class TodaySummary:
    """主人当地一天的概览；``unavailable_sources`` 列出这次没取到的来源。"""

    date: date
    timezone: str
    events: tuple[CalendarEvent, ...]
    reminders: tuple[Reminder, ...]
    todos_due: tuple[Todo, ...]
    commitments_due: tuple[CommitmentDue, ...]
    conflicts: tuple[Conflict, ...]
    unavailable_sources: tuple[str, ...]


class AgendaApi(Protocol):
    """事务的公开入口。"""

    async def create_todo(self, scope: Scope, title: str, *, due: datetime | None = None,
                          matter_id: str | None = None, source: str = "owner",
                          label: Label = OWNER_LABEL) -> Todo:
        """新建待办；``label`` 跟着记录存下（命令处理函数按 ``CommandContext.labels`` 定，
        含外部内容的新建标 ``trust="external"``、待核实，见规范第 7.1 节 R3）。"""
        ...

    async def update_todo(self, scope: Scope, todo_id: str, *, title: str | Unset = UNSET,
                          due: datetime | None | Unset = UNSET,
                          matter_id: str | None | Unset = UNSET,
                          labels: Sequence[Label] | None = None,
                          origin: Origin | None = None) -> Todo:
        """改待办；``UNSET`` 表示不动，``None`` 清空（``due``、``matter_id``）。

        ``labels``、``origin`` 是这次修改的来历（第 2 波 I1 加，L4 B2），原样交给命令总线：非主人
        执行者没给 ``origin`` 时按标签定（含外部内容、或没给标签——含空的——为 ``external_derived``，
        否则 ``butler_drafted``）；没给 ``labels`` 时命令总线按「含外部内容」算。外部内容引出的修改
        被闸门 R1 拒。非主人执行者报 ``origin=owner_said`` 抛 ``PermissionDeniedError``、不派发。
        """
        ...

    async def complete_todo(self, scope: Scope, todo_id: str, *,
                            labels: Sequence[Label] | None = None,
                            origin: Origin | None = None) -> Todo:
        """标记待办完成；``labels``、``origin`` 同 ``update_todo``。"""
        ...

    async def list_todos(self, scope: Scope, *, due_before: datetime | None = None,
                         status: Literal["open", "done"] | None = None) -> list[Todo]:
        """列待办。"""
        ...

    async def create_event(self, scope: Scope, title: str, start: datetime, end: datetime, *,
                           attendees: tuple[str, ...] = (), source: str = "owner",
                           label: Label = OWNER_LABEL) -> CalendarEvent:
        """新建日程；``label`` 同 ``create_todo``。"""
        ...

    async def update_event(self, scope: Scope, event_id: str, *, title: str | Unset = UNSET,
                           start: datetime | Unset = UNSET, end: datetime | Unset = UNSET,
                           attendees: tuple[str, ...] | Unset = UNSET,
                           labels: Sequence[Label] | None = None,
                           origin: Origin | None = None) -> CalendarEvent:
        """改日程；``UNSET`` 表示不动（这些字段都不能清空）；``labels``、``origin`` 同 ``update_todo``。"""
        ...

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> list[CalendarEvent]:
        """列与区间有交集的日程，按开始时间排。"""
        ...

    async def set_reminder(self, scope: Scope, at: datetime, text: str, *,
                           matter_id: str | None = None,
                           label: Label = OWNER_LABEL) -> Reminder:
        """设一条提醒；``label`` 同 ``create_todo``。"""
        ...

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int = 30) -> list[Conflict]:
        """区间内日程两两比较（按开始时间、id 排序，``first_ref`` 是先开始的那条）。

        第二条开始早于第一条结束为 ``overlap``（``gap_minutes`` 为 None）；否则间隔
        小于 ``tight_minutes`` 为 ``tight``（背靠背间隔 0 也算），``gap_minutes`` 取整分钟（向下）。
        """
        ...

    async def today(self, scope: Scope) -> TodaySummary:
        """主人当地今天的概览（时区取主人资料）。"""
        ...
