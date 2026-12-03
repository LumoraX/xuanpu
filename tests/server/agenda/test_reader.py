"""读模型：本地与外部合在一起的日程、待办，撞车，按主人时区的「今天」，以及认引用。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pytest

from server.contexts.agenda.api import CalendarEvent, Conflict, Reminder, Todo
from server.contexts.agenda.application.reader import AgendaReader, Resolved
from server.contexts.agenda.application.store import Put, commit
from server.contexts.agenda.domain.records import (
    CommitmentRecord,
    EventRecord,
    LinkRecord,
    ReminderRecord,
    TodoRecord,
    external_ref,
    new_id,
)
from server.kernel.connectors.sources import ReauthRequired, SourceWriteFailed
from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeCalendar, FakeTodos

if TYPE_CHECKING:
    from server.contexts.agenda.application.store import Kind
    from server.kernel.scope import Label
    from tests.server.agenda.harness import Harness

A = scope_for("own_a")
B = scope_for("own_b")
SH = ZoneInfo("Asia/Shanghai")


def sh(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    """上海当地时间（2026 年）。"""
    return datetime(2026, month, day, hour, minute, tzinfo=SH)


def _event(start: datetime, end: datetime, *, title: str = "会", all_day: bool = False,
           matter_id: str | None = None) -> EventRecord:
    """一条本地日程记录。"""
    return EventRecord(id=new_id("ev"), title=title, description="", start=start, end=end,
                       timezone="Asia/Shanghai", all_day=all_day, matter_id=matter_id,
                       hold_for=None, attendees=(), source="owner", sync="local",
                       target_source=None, attempts=0, last_error_code=None)


def _todo(due: datetime | None, *, title: str = "待办", status: str = "open") -> TodoRecord:
    """一条本地待办记录。"""
    return TodoRecord(id=new_id("td"), title=title, description="", status=status,  # type: ignore[arg-type]
                      due_at=due, matter_id=None, source="owner", sync="local",
                      target_source=None, attempts=0, last_error_code=None)


def _reminder(due: datetime, *, status: str = "scheduled") -> ReminderRecord:
    """一条提醒记录。"""
    return ReminderRecord(id=new_id("rm"), title="吃药", due_at=due, timezone="Asia/Shanghai",
                          repeat="once", status=status, matter_id=None, ref=None)  # type: ignore[arg-type]


def _commitment(due: datetime, *, status: str = "open") -> CommitmentRecord:
    """一条承诺记录。"""
    return CommitmentRecord(id=new_id("cm"), direction="owner_promised", counterpart="老王",
                            counterpart_entity=None, what="回电话", due_at=due,
                            status=status, matter_id=None, source_message_id=None)  # type: ignore[arg-type]


async def _put(h: Harness, kind: Kind, record: Any, label: Label = OWNER_LABEL,
               scope: Any = A) -> str:
    """把一条记录直接写进存储，返回它的 id。"""
    await commit(h.storage, scope, puts=[Put(kind, record.id, record.to_body(), label, None)])
    return str(record.id)


async def _link(h: Harness, kind: str, source_id: str, external_id: str, *,
                matter_id: str | None = None, local_id: str | None = None) -> str:
    """存一份链接，返回外部引用。"""
    ref = external_ref(source_id, external_id)
    link = LinkRecord(id=ref, kind=kind, source_id=source_id,  # type: ignore[arg-type]
                      external_id=external_id, matter_id=matter_id, hold_for=None,
                      local_id=local_id, description="", timezone=None)
    return await _put(h, "link", link)


async def test_merged_events_local_plus_external(h: Harness) -> None:
    """本地一条、外部两条（一条有链接）：按时间排，外部引用与信任、同步状态各对。"""
    calendar = FakeCalendar()
    h.sources.connect("own_a", "calendar", calendar, primary=True)
    ext = calendar.seed(A, title="外面的会", start=sh(1, 9), end=sh(1, 9, 30))
    linked = calendar.seed(A, title="写进去的", start=sh(1, 14), end=sh(1, 15))
    linked_ref = await _link(h, "event", "fake.calendar", linked.external_id, matter_id="mt_1")
    local = await _put(h, "event", _event(sh(1, 10), sh(1, 11), title="本地的会"))
    await _put(h, "event", _event(sh(1, 6), sh(1, 7)))  # 区间之前结束的不在
    await _put(h, "event", _event(sh(2, 9), sh(2, 10)))  # 区间之后开始的不在
    reader = AgendaReader(h.ports)

    events, unavailable = await reader.list_events(A, sh(1, 8), sh(1, 18))
    assert unavailable == ()
    assert [e.ref for e in events] == [
        f"ext:fake.calendar:{ext.external_id}", local, linked_ref]
    first, second, third = events
    assert (first.trust, first.sync, first.source_id, first.title) == (
        "external", "external", "fake.calendar", "外面的会")
    assert (second.trust, second.sync, second.source_id, second.source) == (
        "owner", "local", None, "owner")
    assert (third.sync, third.matter_id) == ("synced", "mt_1")
    assert first.to_api() == CalendarEvent(first.ref, "外面的会", sh(1, 9), sh(1, 9, 30), (),
                                           "fake.calendar", label=EXTERNAL_LABEL)
    assert second.to_api().label == OWNER_LABEL
    assert second.to_api().source == "owner"
    assert second.as_json()["start"] == sh(1, 10).astimezone(UTC).isoformat()
    assert await reader.list_events(B, sh(1, 0), sh(2, 0)) == ([], ())


async def test_pending_push_marks_target(h: Harness) -> None:
    """还没写进正本的本地条目：``sync`` 是 ``pending_push``，``pending_target`` 写明哪一家。"""
    record = _event(sh(1, 10), sh(1, 11))
    pending = replace(record, sync="pending_push", target_source="google.calendar",
                      attempts=1, last_error_code="timeout")
    await _put(h, "event", pending)
    events, _ = await AgendaReader(h.ports).list_events(A, sh(1, 0), sh(2, 0))
    assert [(e.sync, e.pending_target) for e in events] == [("pending_push", "google.calendar")]


async def test_merged_todos(h: Harness) -> None:
    """待办：本地加外部；按状态与 ``due_before`` 过滤；外部完成的只在不限 open 时读。"""
    todos = FakeTodos()
    h.sources.connect("own_a", "todo", todos, primary=True)
    ext_open = todos.seed(A, title="外面的", due=sh(1, 12))
    todos.seed(A, title="外面做完的", due=sh(1, 12), done=True)
    shared = todos.seed(A, title="大家的", assigned_to_owner_only=False)
    mine = await _put(h, "todo", _todo(sh(1, 9), title="本地的"))
    done = await _put(h, "todo", _todo(sh(1, 10), title="做完的", status="done"))
    reader = AgendaReader(h.ports)

    open_items, unavailable = await reader.list_todos(A, status="open")
    assert unavailable == ()
    assert [t.title for t in open_items] == ["本地的", "外面的", "大家的"]
    assert open_items[2].assigned_to_owner_only is False
    assert open_items[1].ref == f"ext:fake.todo:{ext_open.external_id}"
    assert open_items[1].to_api() == Todo(open_items[1].ref, "外面的", sh(1, 12), "open", None,
                                          "fake.todo", label=EXTERNAL_LABEL)
    every, _ = await reader.list_todos(A)
    assert {t.ref for t in every} >= {mine, done, f"ext:fake.todo:{shared.external_id}"}
    assert len(every) == 5
    finished, _ = await reader.list_todos(A, status="done")
    assert {t.title for t in finished} == {"外面做完的", "做完的"}
    early, _ = await reader.list_todos(A, due_before=sh(1, 11))
    assert [t.ref for t in early] == [mine, done]


async def test_external_tight_with_local(h: Harness) -> None:
    """验收 2：外部 8:30–8:50、本地 9:00–10:00 → 过紧，间隔 10 分钟；阈值可以改。"""
    calendar = FakeCalendar()
    h.sources.connect("own_a", "calendar", calendar, primary=True)
    ext = calendar.seed(A, title="外面的", start=sh(1, 8, 30), end=sh(1, 8, 50))
    local = await _put(h, "event", _event(sh(1, 9), sh(1, 10)))
    reader = AgendaReader(h.ports)
    ext_ref = f"ext:fake.calendar:{ext.external_id}"
    found, unavailable = await reader.conflicts(A, sh(1, 0), sh(2, 0))
    assert found == [Conflict("tight", ext_ref, local, 10)] and unavailable == ()
    assert await reader.conflicts(A, sh(1, 0), sh(2, 0), tight_minutes=5) == ([], ())
    assert await reader.conflicts_around(A, local, sh(1, 9), sh(1, 10)) == found
    other = await _put(h, "event", _event(sh(1, 20), sh(1, 21)))
    assert await reader.conflicts_around(A, other, sh(1, 20), sh(1, 21)) == []


async def test_free_and_all_day_ignored(h: Harness) -> None:
    """主人标为空闲的外部日程、全天的本地日程都不算撞车。"""
    calendar = FakeCalendar()
    h.sources.connect("own_a", "calendar", calendar, primary=True)
    calendar.seed(A, title="空闲", start=sh(1, 9), end=sh(1, 10), busy=False)
    await _put(h, "event", _event(sh(1, 0), sh(2, 0), all_day=True, title="全天"))
    await _put(h, "event", _event(sh(1, 9, 30), sh(1, 10, 30)))
    reader = AgendaReader(h.ports)
    events, _ = await reader.list_events(A, sh(1, 0), sh(2, 0))
    assert len(events) == 3
    assert await reader.conflicts(A, sh(1, 0), sh(2, 0)) == ([], ())


async def test_today_shanghai_boundaries(h: Harness) -> None:
    """验收 9：按上海时区定今天；前一天 23:30 结束的不在；逾期待办在 todos_due 且标出。"""
    # 假时钟在 UTC 12-01 00:00，即上海 12-01 08:00
    await _put(h, "event", _event(sh(30, 22, month=11), sh(30, 23, 30, month=11), title="昨晚"))
    late = await _put(h, "event", _event(sh(30, 23, 30, month=11), sh(1, 0, 30), title="跨夜"))
    morning = await _put(h, "event", _event(sh(1, 9), sh(1, 10), title="早会"))
    clash = await _put(h, "event", _event(sh(1, 9, 30), sh(1, 11), title="撞了"))
    await _put(h, "event", _event(sh(2, 0), sh(2, 1), title="明天"))
    overdue = await _put(h, "todo", _todo(sh(29, 18, month=11), title="逾期"))
    due_today = await _put(h, "todo", _todo(sh(1, 23, 59), title="今天"))
    await _put(h, "todo", _todo(sh(2, 0), title="明天"))
    await _put(h, "todo", _todo(sh(1, 12), title="做完了", status="done"))
    await _put(h, "todo", _todo(None, title="没期限"))
    fired = await _put(h, "reminder", _reminder(sh(1, 7), status="fired"))
    later = await _put(h, "reminder", _reminder(sh(1, 21)))
    await _put(h, "reminder", _reminder(sh(1, 12), status="cancelled"))
    await _put(h, "reminder", _reminder(sh(2, 0)))
    promised = await _put(h, "commitment", _commitment(sh(1, 18)))
    await _put(h, "commitment", _commitment(sh(1, 18), status="kept"))
    await _put(h, "commitment", _commitment(sh(2, 9)))

    view = await AgendaReader(h.ports).today(A)
    assert (view.date, view.timezone) == (date(2026, 12, 1), "Asia/Shanghai")
    assert [e.ref for e in view.events] == [late, morning, clash]
    assert [r.id for r in view.reminders] == [fired, later]
    assert [t.ref for t in view.todos_due] == [overdue, due_today]
    assert view.overdue == frozenset({overdue})
    assert [c.id for c in view.commitments_due] == [promised]
    assert view.conflicts == (Conflict("overlap", morning, clash, None),)
    assert view.unavailable_sources == ()

    summary = view.to_api()
    assert summary.date == date(2026, 12, 1)
    assert summary.reminders[0] == Reminder(fired, sh(1, 7), "吃药", None, "fired")
    assert summary.commitments_due[0].title == "回电话"
    assert summary.commitments_due[0].counterparty == "老王"
    assert [t.id for t in summary.todos_due] == [overdue, due_today]
    data = view.as_json()
    assert data["date"] == "2026-12-01"
    assert [t["overdue"] for t in data["todos_due"]] == [True, False]
    assert data["conflicts"] == [{"kind": "overlap", "first_ref": morning,
                                  "second_ref": clash, "gap_minutes": None}]


async def test_today_follows_owner_timezone(h: Harness) -> None:
    """同一时刻，纽约主人的今天还是 11-30。"""
    h.profiles.set("own_b", timezone="America/New_York")
    view = await AgendaReader(h.ports).today(B)
    assert (view.date, view.timezone) == (date(2026, 11, 30), "America/New_York")


async def test_today_lists_unavailable_source(h: Harness) -> None:
    """两家日历一家要重新授权、一家待办写失败：其余与本地照常，名单写明那两家。"""
    google = FakeCalendar(source_id="google.calendar")
    feishu = FakeCalendar(source_id="feishu.calendar")
    todos = FakeTodos(source_id="feishu.todo")
    h.sources.connect("own_a", "calendar", google, primary=True)
    h.sources.connect("own_a", "calendar", feishu)
    h.sources.connect("own_a", "todo", todos, primary=True)
    ext = google.seed(A, title="谷歌的会", start=sh(1, 9), end=sh(1, 10))
    feishu.seed(A, title="飞书的会", start=sh(1, 9), end=sh(1, 10))
    local = await _put(h, "event", _event(sh(1, 9, 30), sh(1, 10, 30)))
    mine = await _put(h, "todo", _todo(sh(1, 12)))
    feishu.fail_next(ReauthRequired("c"))
    todos.fail_next(SourceWriteFailed(True))

    view = await AgendaReader(h.ports).today(A)
    ext_ref = f"ext:google.calendar:{ext.external_id}"
    assert [e.ref for e in view.events] == [ext_ref, local]
    assert view.conflicts == (Conflict("overlap", ext_ref, local, None),)
    assert [t.ref for t in view.todos_due] == [mine]
    assert view.unavailable_sources == ("feishu.calendar", "feishu.todo")
    assert view.to_api().unavailable_sources == ("feishu.calendar", "feishu.todo")


async def test_resolve_local_ext_and_old_id(h: Harness) -> None:
    """认引用：本地 id、外部引用、写进正本前的旧本地 id；认不得的抛 ``NotFoundError``。"""
    reader = AgendaReader(h.ports)
    todo_id = await _put(h, "todo", _todo(None), label=EXTERNAL_LABEL)
    local = await reader.resolve(A, "todo", todo_id)
    assert local.local is not None and local.local.id == todo_id and local.link is None
    assert (local.source_id, local.external_id) == (None, None)

    bare = await reader.resolve(A, "todo", "ext:fake.todo:fake.todo-9")
    assert bare == Resolved(None, None, "fake.todo", "fake.todo-9")

    old_id = new_id("ev")
    ref = await _link(h, "event", "google.calendar", "g-1", local_id=old_id)
    for given in (old_id, ref):
        found = await reader.resolve(A, "event", given)
        assert found.local is None and found.link is not None and found.link.id == ref
        assert (found.source_id, found.external_id) == ("google.calendar", "g-1")

    for kind, missing in (("todo", new_id("td")), ("event", todo_id), ("todo", ref),
                          ("todo", "nonsense"), ("event", "ext:bad")):
        with pytest.raises(NotFoundError):
            await reader.resolve(A, kind, missing)  # type: ignore[arg-type]
    with pytest.raises(NotFoundError):
        await reader.resolve(B, "todo", todo_id)
    with pytest.raises(NotFoundError):
        await reader.resolve(B, "event", old_id)
