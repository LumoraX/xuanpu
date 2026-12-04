"""事务的假实现：待办、日程、提醒、到期承诺按主人隔离；时区取自 ``OwnerProfiles``。

涉及时间的入参必须带时区，没带抛 ``ValueError``。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any, Literal
from zoneinfo import ZoneInfo

from server.contexts.agenda.api import (
    UNSET,
    CalendarEvent,
    CommitmentDue,
    Conflict,
    Reminder,
    TodaySummary,
    Todo,
    Unset,
)
from server.kernel.errors import NotFoundError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox
from tests.fakes.owner import FakeOwnerProfiles

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.kernel.gate.ports import Origin
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope


def _aware(*values: datetime | None) -> None:
    """时间必须带时区，否则抛 ValueError。"""
    for value in values:
        if value is not None and value.utcoffset() is None:
            raise ValueError("时间必须带时区")


def _changes(**fields: Any) -> dict[str, Any]:
    """挑出调用方给了的（不是 ``UNSET``）字段；``None`` 算给了，表示清空。"""
    return {k: v for k, v in fields.items() if not isinstance(v, Unset)}


class FakeAgenda:
    """内存版 ``AgendaApi``。"""

    def __init__(self, storage: MemoryStorage | None = None, *,
                 profiles: OwnerProfiles | None = None,
                 clock: Callable[[], datetime] | None = None) -> None:
        """可共用存储；时区经 ``profiles`` 按主人取（默认全员 Asia/Shanghai）；可注入时钟。"""
        storage = storage or MemoryStorage()
        self._todos = DocBox(storage, "agenda_todos")
        self._events = DocBox(storage, "agenda_events")
        self._reminders = DocBox(storage, "agenda_reminders")
        self._commitments = DocBox(storage, "agenda_commitments")
        self._profiles: OwnerProfiles = profiles or FakeOwnerProfiles()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = count(1)
        self.provenance: list[tuple[str, tuple[Label, ...] | None, Origin | None]] = []
        """测试用：修改类调用收到的来历（方法名，标签，来源），按调用顺序。"""

    async def create_todo(self, scope: Scope, title: str, *, due: datetime | None = None,
                          matter_id: str | None = None, source: str = "owner",
                          label: Label = OWNER_LABEL) -> Todo:
        """新建待办；标签存在文档上，也随值交回。"""
        _aware(due)
        todo = Todo(f"todo_{next(self._ids)}", title, due, "open", matter_id, source, label=label)
        await self._todos.put(scope, todo.id, todo, label=label)
        return todo

    def _note(self, method: str, labels: Sequence[Label] | None,
              origin: Origin | None) -> None:
        """记下一次修改类调用的来历。"""
        self.provenance.append((method, None if labels is None else tuple(labels), origin))

    async def stored_label(self, scope: Scope, ref: str) -> Label | None:
        """测试用：一条待办、日程或提醒存下时带的标签；没有返回 None。"""
        for box in (self._todos, self._events, self._reminders):
            label = await box.label(scope, ref)
            if label is not None:
                return label
        return None

    async def _todo(self, scope: Scope, todo_id: str) -> Todo:
        """取待办，没有抛 NotFoundError。"""
        todo: Todo | None = await self._todos.get(scope, todo_id)
        if todo is None:
            raise NotFoundError(f"没有待办 {todo_id}")
        return todo

    async def update_todo(self, scope: Scope, todo_id: str, *, title: str | Unset = UNSET,
                          due: datetime | None | Unset = UNSET,
                          matter_id: str | None | Unset = UNSET,
                          labels: Sequence[Label] | None = None,
                          origin: Origin | None = None) -> Todo:
        """``UNSET`` 不动，``None`` 清空；来历记进 ``provenance``（假实现不过闸）。"""
        self._note("update_todo", labels, origin)
        if not isinstance(due, Unset):
            _aware(due)
        todo = replace(await self._todo(scope, todo_id),
                       **_changes(title=title, due=due, matter_id=matter_id))
        await self._todos.put(scope, todo.id, todo)
        return todo

    async def complete_todo(self, scope: Scope, todo_id: str, *,
                            labels: Sequence[Label] | None = None,
                            origin: Origin | None = None) -> Todo:
        """标记完成；来历记进 ``provenance``。"""
        self._note("complete_todo", labels, origin)
        todo = replace(await self._todo(scope, todo_id), status="done")
        await self._todos.put(scope, todo.id, todo)
        return todo

    async def list_todos(self, scope: Scope, *, due_before: datetime | None = None,
                         status: Literal["open", "done"] | None = None) -> list[Todo]:
        """列待办；``due_before`` 只留有截止时间且早于它的。"""
        _aware(due_before)
        return [t for t in await self._todos.all(scope)
                if (status is None or t.status == status)
                and (due_before is None or (t.due is not None and t.due < due_before))]

    async def create_event(self, scope: Scope, title: str, start: datetime, end: datetime, *,
                           attendees: tuple[str, ...] = (), source: str = "owner",
                           label: Label = OWNER_LABEL, busy: bool = True) -> CalendarEvent:
        """新建日程；结束不晚于开始则拒绝。标签存在文档上，也随值交回；``busy`` 为假即主人标为空闲。"""
        _aware(start, end)
        if end <= start:
            raise ValueError("日程结束必须晚于开始")
        event = CalendarEvent(f"evt_{next(self._ids)}", title, start, end, attendees, source,
                              label=label, busy=busy)
        await self._events.put(scope, event.id, event, label=label)
        return event

    async def update_event(self, scope: Scope, event_id: str, *, title: str | Unset = UNSET,
                           start: datetime | Unset = UNSET, end: datetime | Unset = UNSET,
                           attendees: tuple[str, ...] | Unset = UNSET,
                           labels: Sequence[Label] | None = None,
                           origin: Origin | None = None) -> CalendarEvent:
        """``UNSET`` 不动；来历记进 ``provenance``。"""
        self._note("update_event", labels, origin)
        event: CalendarEvent | None = await self._events.get(scope, event_id)
        if event is None:
            raise NotFoundError(f"没有日程 {event_id}")
        event = replace(event, **_changes(title=title, start=start, end=end,
                                          attendees=attendees))
        _aware(event.start, event.end)
        if event.end <= event.start:
            raise ValueError("日程结束必须晚于开始")
        await self._events.put(scope, event.id, event)
        return event

    async def list_events(self, scope: Scope, start: datetime,
                          end: datetime) -> list[CalendarEvent]:
        """与 [start, end) 有交集的日程（跨区间的也算），按开始时间排。"""
        _aware(start, end)
        hits = [e for e in await self._events.all(scope) if e.start < end and e.end > start]
        return sorted(hits, key=lambda e: (e.start, e.id))

    async def set_reminder(self, scope: Scope, at: datetime, text: str, *,
                           matter_id: str | None = None,
                           label: Label = OWNER_LABEL) -> Reminder:
        """设提醒，状态 scheduled。标签存在文档上。"""
        _aware(at)
        reminder = Reminder(f"rem_{next(self._ids)}", at, text, matter_id, "scheduled")
        await self._reminders.put(scope, reminder.id, reminder, label=label)
        return reminder

    async def add_commitment(self, scope: Scope, commitment: CommitmentDue) -> None:
        """测试用：放进一件承诺（真实现里它来自委托与记忆）；没带标签的按主人的记。"""
        _aware(commitment.due_at)
        if commitment.label is None:
            commitment = replace(commitment, label=OWNER_LABEL)
        await self._commitments.put(scope, commitment.id, commitment,
                                    label=commitment.label or OWNER_LABEL)

    async def conflicts(self, scope: Scope, start: datetime, end: datetime, *,
                        tight_minutes: int = 30) -> list[Conflict]:
        """两两比较：后一条开始早于前一条结束为 overlap，否则间隔小于阈值为 tight。"""
        events = await self.list_events(scope, start, end)
        out: list[Conflict] = []
        for i, first in enumerate(events):
            for second in events[i + 1:]:
                if second.start < first.end:
                    out.append(Conflict("overlap", first.id, second.id, None))
                    continue
                gap = second.start - first.end
                if gap < timedelta(minutes=tight_minutes):
                    out.append(Conflict("tight", first.id, second.id,
                                        int(gap.total_seconds() // 60)))
        return out

    async def today(self, scope: Scope) -> TodaySummary:
        """主人当地今天：日程、提醒、今天及以前到期未完成的待办、到期承诺、冲突。"""
        timezone = (await self._profiles.profile(scope)).timezone
        tz = ZoneInfo(timezone)
        day = self._clock().astimezone(tz).date()
        lo = datetime(day.year, day.month, day.day, tzinfo=tz)
        hi = lo + timedelta(days=1)
        events = await self.list_events(scope, lo, hi)
        reminders = [r for r in await self._reminders.all(scope)
                     if lo <= r.at < hi and r.status != "cancelled"]
        commitments: list[CommitmentDue] = [c for c in await self._commitments.all(scope)
                                            if lo <= c.due_at < hi]
        due = await self.list_todos(scope, due_before=hi, status="open")
        return TodaySummary(day, timezone, tuple(events),
                            tuple(sorted(reminders, key=lambda r: r.at)), tuple(due),
                            tuple(sorted(commitments, key=lambda c: c.due_at)),
                            tuple(await self.conflicts(scope, lo, hi)), ())
