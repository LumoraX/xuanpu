"""事务的假实现：待办、日程、提醒按主人隔离。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from server.contexts.agenda.api import CalendarEvent, Conflict, Reminder, TodaySummary, Todo
from server.kernel.errors import NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import Scope


class FakeAgenda:
    """内存版 ``AgendaApi``；时区取构造参数。"""

    def __init__(self, storage: MemoryStorage | None = None, *, timezone: str = "UTC",
                 clock: Callable[[], datetime] | None = None) -> None:
        """可共用存储，注入时区与时钟。"""
        storage = storage or MemoryStorage()
        self._todos = DocBox(storage, "agenda_todos")
        self._events = DocBox(storage, "agenda_events")
        self._reminders = DocBox(storage, "agenda_reminders")
        self._timezone = timezone
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = count(1)

    async def create_todo(self, scope: Scope, title: str, *, due: datetime | None = None,
                          matter_id: str | None = None, source: str = "owner") -> Todo:
        """新建待办。"""
        todo = Todo(f"todo_{next(self._ids)}", title, due, "open", matter_id, source)
        await self._todos.put(scope, todo.id, todo)
        return todo

    async def _todo(self, scope: Scope, todo_id: str) -> Todo:
        """取待办，没有抛 NotFoundError。"""
        todo: Todo | None = await self._todos.get(scope, todo_id)
        if todo is None:
            raise NotFoundError(f"没有待办 {todo_id}")
        return todo

    async def update_todo(self, scope: Scope, todo_id: str, *, title: str | None = None,
                          due: datetime | None = None, matter_id: str | None = None) -> Todo:
        """改给了的字段。"""
        todo = await self._todo(scope, todo_id)
        pairs = (("title", title), ("due", due), ("matter_id", matter_id))
        changes: dict[str, Any] = {k: v for k, v in pairs if v is not None}
        todo = replace(todo, **changes)
        await self._todos.put(scope, todo.id, todo)
        return todo

    async def complete_todo(self, scope: Scope, todo_id: str) -> Todo:
        """标记完成。"""
        todo = replace(await self._todo(scope, todo_id), status="done")
        await self._todos.put(scope, todo.id, todo)
        return todo

    async def list_todos(self, scope: Scope, *, due_before: datetime | None = None,
                         status: Literal["open", "done"] | None = None) -> list[Todo]:
        """列待办；``due_before`` 只留有截止时间且早于它的。"""
        return [t for t in await self._todos.all(scope)
                if (status is None or t.status == status)
                and (due_before is None or (t.due is not None and t.due < due_before))]

    async def create_event(self, scope: Scope, title: str, start: datetime, end: datetime, *,
                           attendees: tuple[str, ...] = (), source: str = "owner"
                           ) -> CalendarEvent:
        """新建日程；结束不晚于开始则拒绝。"""
        if end <= start:
            raise ValueError("日程结束必须晚于开始")
        event = CalendarEvent(f"evt_{next(self._ids)}", title, start, end, attendees, source)
        await self._events.put(scope, event.id, event)
        return event

    async def update_event(self, scope: Scope, event_id: str, *, title: str | None = None,
                           start: datetime | None = None, end: datetime | None = None,
                           attendees: tuple[str, ...] | None = None) -> CalendarEvent:
        """改给了的字段。"""
        event: CalendarEvent | None = await self._events.get(scope, event_id)
        if event is None:
            raise NotFoundError(f"没有日程 {event_id}")
        changes: dict[str, Any] = {k: v for k, v in (("title", title), ("start", start), ("end", end),
                                     ("attendees", attendees)) if v is not None}
        event = replace(event, **changes)
        if event.end <= event.start:
            raise ValueError("日程结束必须晚于开始")
        await self._events.put(scope, event.id, event)
        return event

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> list[CalendarEvent]:
        """与 [start, end) 有交集的日程，按开始时间排。"""
        hits = [e for e in await self._events.all(scope) if e.start < end and e.end > start]
        return sorted(hits, key=lambda e: e.start)

    async def set_reminder(self, scope: Scope, at: datetime, text: str) -> Reminder:
        """设提醒。"""
        reminder = Reminder(f"rem_{next(self._ids)}", at, text)
        await self._reminders.put(scope, reminder.id, reminder)
        return reminder

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int = 30) -> list[Conflict]:
        """按开始时间排好后看相邻两条：重叠，或间隔小于阈值（分钟）。"""
        events = await self.list_events(scope, start, end)
        out: list[Conflict] = []
        for first, second in zip(events, events[1:], strict=False):
            gap = (second.start - first.end).total_seconds() / 60
            if gap < 0:
                out.append(Conflict("overlap", first.id, second.id, None))
            elif gap < tight_minutes:
                out.append(Conflict("tight", first.id, second.id, int(gap)))
        return out

    async def today(self, scope: Scope) -> TodaySummary:
        """主人当地今天：日程、提醒、今天及以前到期未完成的待办、冲突。"""
        tz = ZoneInfo(self._timezone)
        day = self._clock().astimezone(tz).date()
        lo = datetime(day.year, day.month, day.day, tzinfo=tz)
        hi = lo + timedelta(days=1)
        events = await self.list_events(scope, lo, hi)
        reminders = [r for r in await self._reminders.all(scope) if lo <= r.at < hi]
        due = [t for t in await self.list_todos(scope, due_before=hi, status="open")]
        return TodaySummary(day, self._timezone, tuple(events),
                            tuple(sorted(reminders, key=lambda r: r.at)), tuple(due), (),
                            tuple(await self.conflicts(scope, lo, hi)), ())
