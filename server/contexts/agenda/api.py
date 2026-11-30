"""事务上下文（待办、日程、提醒）的公开协议与值类型（规范第 7.7 节）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import date, datetime

    from server.kernel.scope import Scope


@dataclass(frozen=True)
class Todo:
    """一条待办。"""

    id: str
    title: str
    due: datetime | None
    status: Literal["open", "done"]
    matter_id: str | None
    source: str


@dataclass(frozen=True)
class CalendarEvent:
    """一条日程。"""

    id: str
    title: str
    start: datetime
    end: datetime
    attendees: tuple[str, ...]
    source: str


@dataclass(frozen=True)
class Reminder:
    """一条提醒（规范未列字段，取最小集）。"""

    id: str
    at: datetime
    text: str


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
    commitments_due: tuple[str, ...]
    conflicts: tuple[Conflict, ...]
    unavailable_sources: tuple[str, ...]


class AgendaApi(Protocol):
    """事务的公开入口。"""

    async def create_todo(self, scope: Scope, title: str, *, due: datetime | None = None,
                          matter_id: str | None = None, source: str = "owner") -> Todo:
        """新建待办。"""
        ...

    async def update_todo(self, scope: Scope, todo_id: str, *, title: str | None = None,
                          due: datetime | None = None, matter_id: str | None = None) -> Todo:
        """改待办；只改给了的字段。"""
        ...

    async def complete_todo(self, scope: Scope, todo_id: str) -> Todo:
        """标记待办完成。"""
        ...

    async def list_todos(self, scope: Scope, *, due_before: datetime | None = None,
                         status: Literal["open", "done"] | None = None) -> list[Todo]:
        """列待办。"""
        ...

    async def create_event(self, scope: Scope, title: str, start: datetime, end: datetime, *,
                           attendees: tuple[str, ...] = (), source: str = "owner"
                           ) -> CalendarEvent:
        """新建日程。"""
        ...

    async def update_event(self, scope: Scope, event_id: str, *, title: str | None = None,
                           start: datetime | None = None, end: datetime | None = None,
                           attendees: tuple[str, ...] | None = None) -> CalendarEvent:
        """改日程；只改给了的字段。"""
        ...

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> list[CalendarEvent]:
        """列与区间有交集的日程，按开始时间排。"""
        ...

    async def set_reminder(self, scope: Scope, at: datetime, text: str) -> Reminder:
        """设一条提醒。"""
        ...

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int = 30) -> list[Conflict]:
        """区间内日程的冲突：重叠，或相邻两条间隔小于 ``tight_minutes``。"""
        ...

    async def today(self, scope: Scope) -> TodaySummary:
        """主人当地今天的概览。"""
        ...
