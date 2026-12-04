"""读模型的视图：本地文档与外部条目合在一起后的日程、待办与「今天」。

视图是冻结 dataclass，``as_json()`` 给查询与命令结果用（时间一律 UTC ISO 字符串），``to_api()``
转成 ``AgendaApi`` 的值类型。合并规则（设计稿 5.2）：

- 本地条目的 ``sync`` 取记录的 ``sync``（``local`` 或 ``pending_push``，后者的 ``pending_target``
  写明还没写进哪一家）；
- 外部条目有链接的是 ``synced``（补上链接里的 ``matter_id``、``hold_for``），没链接的是 ``external``；
- ``trust`` 取文档标签或来源条目标签的信任，``label`` 是那个标签本身（``to_api()`` 交给调用方，
  JSON 里是 ``{"compartment", "trust", "sensitivity"}``）；
- 描述（与日程的时区）：本地条目取记录的；外部条目取链接上记的，没链接为空。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.agenda.api import (
    CalendarEvent,
    CommitmentDue,
    Conflict,
    Reminder,
    TodaySummary,
    Todo,
)
from server.contexts.agenda.domain.records import (
    EventRecord,
    LinkRecord,
    TodoRecord,
    external_ref,
)
from server.kernel.export import label_row
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.contexts.agenda.domain.records import CommitmentRecord, ReminderRecord
    from server.kernel.connectors.sources import ExternalEvent, ExternalTodo
    from server.kernel.scope import Trust
    from server.kernel.storage.ports import Document

ViewSync = Literal["local", "pending_push", "synced", "external"]
"""合并视图里一条的同步状态：只在本地、等写进正本、已写进正本（有链接）、来源那边原有的。"""


def _json_value(value: Any) -> Any:
    """一个字段值的 JSON 形状：时间转 UTC ISO 字符串，日期转 ISO 日期，元组与集合转列表。"""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, tuple | frozenset):
        return [_json_value(v) for v in value]
    if isinstance(value, Label):
        return label_row(value)
    return value


def label_from_json(raw: Mapping[str, Any]) -> Label:
    """视图 JSON 里的 ``label`` 还原成标签（与 ``kernel.export.label_row`` 对称）。"""
    comp = raw["compartment"]
    return Label(Compartment(comp["kind"], comp["realm_id"]), raw["trust"], raw["sensitivity"])


def _fields_json(obj: Any) -> dict[str, Any]:
    """dataclass 全部字段的 JSON 形状。"""
    return {f.name: _json_value(getattr(obj, f.name)) for f in fields(obj)}


def record_json(record: Any) -> dict[str, Any]:
    """一条记录的 JSON 形状：``id`` 加记录正文（时间已是 UTC ISO 字符串）。"""
    return {"id": record.id, **record.to_body()}


def conflict_json(conflict: Conflict) -> dict[str, Any]:
    """一条撞车的 JSON 形状。"""
    return _fields_json(conflict)


@dataclass(frozen=True)
class EventView:
    """合并视图里的一条日程。

    Attributes:
        ref: 本地 id（``ev_``）或外部引用（``ext:<source_id>:<external_id>``）。
        description: 主人写的描述；外部条目取链接上记的（来源的草稿没有备注字段）。
        source: 本地条目是记录的 ``source``（如 ``owner``）；外部条目是来源 id。
        source_id: 外部条目的来源 id；本地条目为 None。
        pending_target: ``pending_push`` 时还没写进的那一家；其余为 None。
        busy: 主人标为空闲的为 False，不算撞车。
        organizer_is_owner: 组织者是不是主人（本地条目总是）。
    """

    ref: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    busy: bool
    attendees: tuple[str, ...]
    source: str
    source_id: str | None
    matter_id: str | None
    hold_for: str | None
    sync: ViewSync
    pending_target: str | None
    trust: Trust
    organizer_is_owner: bool
    description: str
    timezone: str | None
    label: Label

    def to_api(self) -> CalendarEvent:
        """转成 ``AgendaApi`` 的 ``CalendarEvent``：``source`` 外部的取来源 id，带存着的标签。"""
        return CalendarEvent(id=self.ref, title=self.title, start=self.start, end=self.end,
                             attendees=self.attendees, source=self.source_id or self.source,
                             label=self.label, busy=self.busy)

    def as_json(self) -> dict[str, Any]:
        """JSON 形状。"""
        return _fields_json(self)


@dataclass(frozen=True)
class TodoView:
    """合并视图里的一条待办；``assigned_to_owner_only`` 为假的外部待办第一版只读。"""

    ref: str
    title: str
    due: datetime | None
    status: Literal["open", "done"]
    matter_id: str | None
    source: str
    source_id: str | None
    sync: ViewSync
    pending_target: str | None
    trust: Trust
    assigned_to_owner_only: bool
    description: str
    label: Label

    def to_api(self) -> Todo:
        """转成 ``AgendaApi`` 的 ``Todo``：``source`` 外部的取来源 id，带存着的标签。"""
        return Todo(id=self.ref, title=self.title, due=self.due, status=self.status,
                    matter_id=self.matter_id, source=self.source_id or self.source,
                    label=self.label)

    def as_json(self) -> dict[str, Any]:
        """JSON 形状。"""
        return _fields_json(self)


def reminder_to_api(reminder: ReminderRecord) -> Reminder:
    """提醒记录转成 ``AgendaApi`` 的 ``Reminder``。"""
    return Reminder(id=reminder.id, at=reminder.due_at, text=reminder.title,
                    matter_id=reminder.matter_id, status=reminder.status)


def commitment_to_api(commitment: CommitmentRecord, label: Label) -> CommitmentDue:
    """承诺记录（与它文档上的标签）转成 ``AgendaApi`` 的 ``CommitmentDue``；对方为空串时是 None。"""
    return CommitmentDue(id=commitment.id, title=commitment.what, due_at=commitment.due_at,
                         counterparty=commitment.counterpart or None, label=label)


@dataclass(frozen=True)
class TodayView:
    """主人当地今天的概览；``overdue`` 是 ``todos_due`` 里已逾期那些的引用，
    ``commitment_labels`` 是各到期承诺（按 id）文档上的标签。"""

    date: date
    timezone: str
    events: tuple[EventView, ...]
    reminders: tuple[ReminderRecord, ...]
    todos_due: tuple[TodoView, ...]
    overdue: frozenset[str]
    commitments_due: tuple[CommitmentRecord, ...]
    conflicts: tuple[Conflict, ...]
    unavailable_sources: tuple[str, ...]
    commitment_labels: Mapping[str, Label]

    def to_api(self) -> TodaySummary:
        """转成 ``AgendaApi`` 的 ``TodaySummary``。"""
        return TodaySummary(
            date=self.date, timezone=self.timezone,
            events=tuple(e.to_api() for e in self.events),
            reminders=tuple(reminder_to_api(r) for r in self.reminders),
            todos_due=tuple(t.to_api() for t in self.todos_due),
            commitments_due=tuple(commitment_to_api(c, self.commitment_labels[c.id])
                                  for c in self.commitments_due),
            conflicts=self.conflicts, unavailable_sources=self.unavailable_sources)

    def as_json(self) -> dict[str, Any]:
        """JSON 形状：每条待办带 ``overdue``（逾期为 true）。"""
        return {
            "date": self.date.isoformat(),
            "timezone": self.timezone,
            "events": [e.as_json() for e in self.events],
            "reminders": [record_json(r) for r in self.reminders],
            "todos_due": [{**t.as_json(), "overdue": t.ref in self.overdue}
                          for t in self.todos_due],
            "commitments_due": [record_json(c) for c in self.commitments_due],
            "conflicts": [conflict_json(c) for c in self.conflicts],
            "unavailable_sources": list(self.unavailable_sources),
        }


# ---- 从文档与外部条目造视图 ----


def _pending_target(sync: str, target_source: str | None) -> str | None:
    """``pending_push`` 时还没写进的那一家；其余为 None。"""
    return target_source if sync == "pending_push" else None


def _link_of(link: Document | None) -> LinkRecord | None:
    """读回链接记录；没有链接返回 None。"""
    return None if link is None else LinkRecord.from_body(link.id, link.body)


def event_from_local(doc: Document) -> EventView:
    """本地日程文档 → 视图（本地日程按构造只有主人自己、组织者是主人、不是空闲）。"""
    r = EventRecord.from_body(doc.id, doc.body)
    return EventView(
        ref=r.id, title=r.title, start=r.start, end=r.end, all_day=r.all_day, busy=True,
        attendees=r.attendees, source=r.source, source_id=None, matter_id=r.matter_id,
        hold_for=r.hold_for, sync=r.sync, pending_target=_pending_target(r.sync, r.target_source),
        trust=doc.label.trust, organizer_is_owner=True, description=r.description,
        timezone=r.timezone, label=doc.label)


def event_from_external(event: ExternalEvent, link: Document | None) -> EventView:
    """外部日程（与它的链接，若有）→ 视图。"""
    linked = _link_of(link)
    return EventView(
        ref=external_ref(event.source_id, event.external_id), title=event.title,
        start=event.start, end=event.end, all_day=event.all_day, busy=event.busy,
        attendees=event.attendees, source=event.source_id, source_id=event.source_id,
        matter_id=None if linked is None else linked.matter_id,
        hold_for=None if linked is None else linked.hold_for,
        sync="external" if linked is None else "synced", pending_target=None,
        trust=event.label.trust, organizer_is_owner=event.organizer_is_owner,
        description="" if linked is None else linked.description,
        timezone=None if linked is None else linked.timezone, label=event.label)


def todo_from_local(doc: Document) -> TodoView:
    """本地待办文档 → 视图（本地待办总是只派给主人）。"""
    r = TodoRecord.from_body(doc.id, doc.body)
    return TodoView(
        ref=r.id, title=r.title, due=r.due_at, status=r.status, matter_id=r.matter_id,
        source=r.source, source_id=None, sync=r.sync,
        pending_target=_pending_target(r.sync, r.target_source), trust=doc.label.trust,
        assigned_to_owner_only=True, description=r.description, label=doc.label)


def todo_from_external(todo: ExternalTodo, link: Document | None) -> TodoView:
    """外部待办（与它的链接，若有）→ 视图。"""
    linked = _link_of(link)
    return TodoView(
        ref=external_ref(todo.source_id, todo.external_id), title=todo.title, due=todo.due,
        status="done" if todo.done else "open",
        matter_id=None if linked is None else linked.matter_id,
        source=todo.source_id, source_id=todo.source_id,
        sync="external" if linked is None else "synced", pending_target=None,
        trust=todo.label.trust, assigned_to_owner_only=todo.assigned_to_owner_only,
        description="" if linked is None else linked.description, label=todo.label)


def todo_view_of(record: TodoRecord, *, ref: str, source_id: str | None,
                 label: Label) -> TodoView:
    """刚写下的一条待办的视图：``source_id`` 不空表示已写进那一家正本（``ref`` 是外部引用）。"""
    sync: ViewSync = "synced" if source_id is not None else record.sync
    return TodoView(
        ref=ref, title=record.title, due=record.due_at, status=record.status,
        matter_id=record.matter_id, source=source_id or record.source, source_id=source_id,
        sync=sync, pending_target=None if source_id else _pending_target(
            record.sync, record.target_source),
        trust=label.trust, assigned_to_owner_only=True, description=record.description,
        label=label)


def event_view_of(record: EventRecord, *, ref: str, source_id: str | None,
                  label: Label) -> EventView:
    """刚写下的一条日程的视图：写进正本的参与人只有主人（传给来源的是空元组）。"""
    sync: ViewSync = "synced" if source_id is not None else record.sync
    return EventView(
        ref=ref, title=record.title, start=record.start, end=record.end,
        all_day=record.all_day, busy=True,
        attendees=() if source_id is not None else record.attendees,
        source=source_id or record.source, source_id=source_id, matter_id=record.matter_id,
        hold_for=record.hold_for, sync=sync,
        pending_target=None if source_id else _pending_target(record.sync, record.target_source),
        trust=label.trust, organizer_is_owner=True, description=record.description,
        timezone=record.timezone, label=label)


__all__ = [
    "EventView",
    "TodayView",
    "TodoView",
    "ViewSync",
    "commitment_to_api",
    "conflict_json",
    "event_from_external",
    "event_from_local",
    "event_view_of",
    "label_from_json",
    "record_json",
    "reminder_to_api",
    "todo_from_external",
    "todo_from_local",
    "todo_view_of",
]
